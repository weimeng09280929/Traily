"""用户自带模型接口：地址规范化、配置校验、错误翻译。

这一组只测纯函数，不碰网络也不建 provider——探测那部分要真连上游，
在本机跑会因网络环境而漂移，测它的意义不如测「用户填错时看到什么话」。
"""

import pytest

from core.llm import user_endpoint
from core.llm.user_endpoint import (
    EndpointConfig,
    EndpointError,
    normalize_base_url,
    validate,
)


class TestNormalizeBaseUrl:
    def test_strips_chat_completions_tail(self):
        # 文档里给的是完整端点，SDK 要的是 base。剥掉尾巴而不是拒掉，
        # 否则用户会觉得「明明按文档填的却不行」。
        assert (normalize_base_url("https://api.example.com/v1/chat/completions")
                == "https://api.example.com/v1")

    def test_strips_tail_without_version(self):
        assert (normalize_base_url("https://api.example.com/chat/completions")
                == "https://api.example.com/v1")

    def test_keeps_versioned_base(self):
        assert normalize_base_url("https://api.example.com/v1") == "https://api.example.com/v1"

    def test_appends_v1_to_bare_host(self):
        assert normalize_base_url("https://api.example.com") == "https://api.example.com/v1"

    def test_keeps_non_v1_version_segment(self):
        # 有些服务用 /api/v2 这类前缀，已经带了版本段就不该再补 /v1
        assert (normalize_base_url("https://api.example.com/api/v2")
                == "https://api.example.com/api/v2")

    def test_strips_trailing_slash(self):
        assert normalize_base_url("https://api.example.com/v1/") == "https://api.example.com/v1"

    def test_preserves_port(self):
        assert normalize_base_url("http://localhost:8000") == "http://localhost:8000/v1"

    def test_preserves_path_prefix(self):
        # 自建反代常挂在子路径下，这个前缀必须留着
        assert (normalize_base_url("https://proxy.example.com/team-a/chat/completions")
                == "https://proxy.example.com/team-a/v1")

    def test_rejects_empty(self):
        with pytest.raises(EndpointError, match="不能为空"):
            normalize_base_url("")

    def test_rejects_whitespace_only(self):
        with pytest.raises(EndpointError, match="不能为空"):
            normalize_base_url("   ")

    def test_rejects_missing_scheme(self):
        # 用户很容易漏掉 https://，直接拼会变成相对路径
        with pytest.raises(EndpointError, match="http"):
            normalize_base_url("api.example.com/v1")

    def test_rejects_missing_host(self):
        with pytest.raises(EndpointError, match="域名"):
            normalize_base_url("https://")


class TestValidate:
    def _cfg(self, **overrides):
        base = dict(base_url="https://api.example.com/v1", model="gpt-4o", api_key="sk-test-123456")
        base.update(overrides)
        return EndpointConfig(**base)

    def test_returns_normalized_config(self):
        cfg = validate(self._cfg(base_url="https://api.example.com/v1/chat/completions"))
        assert cfg.base_url == "https://api.example.com/v1"
        assert cfg.model == "gpt-4o"

    def test_strips_whitespace_from_fields(self):
        cfg = validate(self._cfg(model="  gpt-4o  ", api_key="  sk-abc  "))
        assert cfg.model == "gpt-4o"
        assert cfg.api_key == "sk-abc"

    def test_rejects_empty_key(self):
        with pytest.raises(EndpointError, match="API Key"):
            validate(self._cfg(api_key=""))

    def test_rejects_empty_model(self):
        with pytest.raises(EndpointError, match="模型名称"):
            validate(self._cfg(model="   "))

    def test_rejects_unknown_protocol(self):
        with pytest.raises(EndpointError, match="不支持的协议"):
            validate(self._cfg(protocol="grpc"))

    def test_responses_protocol_explains_why_not_supported(self):
        # 不能只说"暂不支持"：用户得知道是协议没适配，而不是他填错了
        with pytest.raises(EndpointError) as exc:
            validate(self._cfg(protocol="responses"))
        assert "Chat Completions" in str(exc.value)

    def test_keeps_capability_flags(self):
        cfg = validate(self._cfg(tools=True, vision=True, reasoning=True))
        assert (cfg.tools, cfg.vision, cfg.reasoning) == (True, True, True)


class TestReadableError:
    class _Boom(Exception):
        def __init__(self, status=None, text=""):
            super().__init__(text or "boom")
            if status is not None:
                self.status_code = status
            if text:
                self.response = type("R", (), {"text": text})()

    def test_401_points_at_key(self):
        text = user_endpoint._readable_error(self._Boom(401, "invalid api key"))
        assert "API Key" in text
        assert "401" in text

    def test_404_mentions_v1(self):
        # 404 最常见的原因就是漏了或多写了 /v1，这句提示直接省一轮排查
        text = user_endpoint._readable_error(self._Boom(404))
        assert "404" in text and "/v1" in text

    def test_429_says_rate_limited(self):
        assert "限流" in user_endpoint._readable_error(self._Boom(429))

    def test_unmapped_status_keeps_code(self):
        text = user_endpoint._readable_error(self._Boom(500, "internal"))
        assert "500" in text and "internal" in text

    def test_timeout_by_class_name(self):
        class APITimeoutError(Exception):
            pass

        assert "超时" in user_endpoint._readable_error(APITimeoutError())

    def test_connection_error_by_class_name(self):
        class APIConnectionError(Exception):
            pass

        assert "无法连接" in user_endpoint._readable_error(APIConnectionError())

    def test_falls_back_to_message(self):
        assert "自定义失败" in user_endpoint._readable_error(RuntimeError("自定义失败"))


class TestMaskedKey:
    def test_masks_middle(self):
        cfg = EndpointConfig(base_url="https://x/v1", model="m", api_key="sk-1234567890abcdef")
        masked = cfg.masked_key()
        assert masked.startswith("sk-1") and masked.endswith("cdef")
        assert "567890ab" not in masked

    def test_short_key_fully_hidden(self):
        cfg = EndpointConfig(base_url="https://x/v1", model="m", api_key="short")
        assert cfg.masked_key() == "***"

    def test_empty_key_returns_empty(self):
        cfg = EndpointConfig(base_url="https://x/v1", model="m", api_key="")
        assert cfg.masked_key() == ""
