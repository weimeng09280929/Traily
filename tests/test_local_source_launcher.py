"""Launcher network boundary: no actual source or model requests."""
import pytest
import requests
from core.llm import LLMRegistry
from core.research_tasks import sources
from tools.serve_local import disable_live_calls

@pytest.mark.parametrize('model,sources_enabled',[(False,False),(True,False),(False,True),(True,True)])
def test_independent_source_and_model_opt_in(monkeypatch,model,sources_enabled):
    original_sources=sources.SOURCE_FUNCS
    original_request=requests.sessions.Session.request
    original_factory=LLMRegistry.__dict__['from_config']
    monkeypatch.setattr(sources,'SOURCE_FUNCS',original_sources)
    monkeypatch.setattr(requests.sessions.Session,'request',original_request)
    monkeypatch.setattr(LLMRegistry,'from_config',original_factory)
    disable_live_calls(allow_model=model,allow_sources=sources_enabled)
    assert (sources.SOURCE_FUNCS is original_sources)==sources_enabled
    assert (requests.sessions.Session.request is original_request)==sources_enabled
    assert (LLMRegistry.__dict__['from_config'] is original_factory)==model
    if not sources_enabled:
        result=sources.call_source('openalex','offline test',max_results=1,timeout=1)
        assert result.status=='error' and result.error_class=='local_calls_disabled'
        assert not result.retryable and '未启用' in result.error


def test_bibliography_only_does_not_enable_models_or_search(monkeypatch):
    called=[]
    def transport(session,method,url,*args,**kwargs):
        called.append((method,url));return "bibliography response"
    monkeypatch.setattr(requests.sessions.Session,"request",transport)
    monkeypatch.setattr(sources,"SOURCE_FUNCS",dict(sources.SOURCE_FUNCS))
    monkeypatch.setattr(LLMRegistry,"from_config",LLMRegistry.__dict__["from_config"])
    disable_live_calls(allow_bibliography=True)
    with requests.Session() as session:
        for url in ("https://api.crossref.org/works/10.1145%2Ftest","https://api.openalex.org/works"):
            assert session.get(url)=="bibliography response"
        for method,url in (("POST","https://api.crossref.org/works"),("GET","https://example.org/works"),("GET","https://api.openalex.org/authors"),("GET","https://api.crossref.org.evil.test/works")):
            with pytest.raises(RuntimeError):session.request(method,url)
    assert len(called)==2
    with pytest.raises(RuntimeError):LLMRegistry.from_config(None)
    assert sources.call_source("openalex","offline test",max_results=1,timeout=1).status=="error"


def test_discovery_is_separate_from_bibliography_and_not_a_crawler(monkeypatch):
    from core.tools.discovery_sources import PUBLICATION_SOURCES
    calls=[]
    def transport(session,method,url,*args,**kwargs):calls.append(url);return "allowed"
    monkeypatch.setattr(requests.sessions.Session,"request",transport)
    monkeypatch.setattr(sources,"SOURCE_FUNCS",dict(sources.SOURCE_FUNCS))
    monkeypatch.setattr(LLMRegistry,"from_config",LLMRegistry.__dict__["from_config"])
    monkeypatch.setenv("SRA_ALLOW_DISCOVERY_SOURCES","0")
    disable_live_calls(allow_bibliography=True)
    with pytest.raises(RuntimeError):requests.get(PUBLICATION_SOURCES['nisl'])
    monkeypatch.setattr(requests.sessions.Session,"request",transport)
    disable_live_calls(allow_discovery=True)
    assert requests.get(PUBLICATION_SOURCES['nisl'])=="allowed"
    assert requests.get(PUBLICATION_SOURCES['seclab'])=="allowed"
    for url in ('http://127.0.0.1/','https://example.org/','https://api.crossref.org/works','https://netsec.ccert.edu.cn/chs/publications/?url=http://127.0.0.1'):
        with pytest.raises(RuntimeError):requests.get(url)
    assert len(calls)==2
