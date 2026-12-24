/* Same edition and applicability presentation in chat and in the paper library. */
window.SRA_CHANNEL_EVALUATION = (() => {
    "use strict";
    function el(tag, text, cls) {
        const item = document.createElement(tag);
        if (text != null) item.textContent = text;
        if (cls) item.className = cls;
        return item;
    }
    function link(host, url, label) {
        if (!/^https?:\/\//i.test(url || "")) return;
        const a = el("a", label);
        a.href = url; a.target = "_blank"; a.rel = "noopener noreferrer";
        host.append(a);
    }
    function select(host, label, items, current, change) {
        const wrap = el("label", label), input = el("select");
        input.setAttribute("aria-label", label);
        for (const [value, text] of items) input.add(new Option(text, value));
        input.value = String(current ?? "");
        input.onchange = () => change(input.value);
        wrap.append(input); host.append(wrap);
    }
    function resultText(row) {
        if (row.system === "SCIE") return row.indexed === true ? "已收录" : row.indexed === false ? "未收录" : "收录状态未知";
        return row.system === "JCR_JIF" ? "Q" + row.quartile : row.quartile + " 区";
    }
    const measures = [
        ["SCIE", "SCIE 收录", "coverage", "scie_version"],
        ["JCR_JIF", "JCR JIF 学科分区", "jif_category", "jcr_version"],
        ["CAS", "中科院大类分区", "major", "cas_version"],
        ["CAS", "中科院小类分区", "minor", "cas_version"],
    ];
    function summary(result) {
        if (!result || result.status === "pending") return "待确认发表出处";
        const c = result.ccf, entry = c.entry;
        const venue = (entry ? (result.kind === "conference" ? "会议场所 " : "期刊 ") : "") + c.label;
        const version = entry ? " · 第七版 · " + (entry.scope || c.catalog?.scope) : "";
        if (result.kind === "conference") return venue + version + " · 本篇" + (c.applicability?.label || "类型待核对");
        if (result.kind !== "journal") return venue;
        const verified = measures.flatMap(([key, title, level]) => {
            const rows = (result.journals[key]?.rows || []).filter(r => r.subject_level === level);
            return rows.length ? [title + " " + (rows.length > 1 ? rows.length + " 项学科结果" :
                (key === "SCIE" ? "" : rows[0].subject + " ") + resultText(rows[0]))] : [];
        });
        return venue + version + " · " + (result.year || "年份未知") + " " +
            (verified.length ? verified.join(" · ") : "收录与分区待核验");
    }
    function render(host, result, reload, choices = {}) {
        host.classList.add("ce-report");
        host.replaceChildren();
        if (!result || result.status === "pending") {
            host.append(el("p","待确认发表出处")); return;
        }
        const c = result.ccf, catalog = c.catalog, entry = c.entry, eligibility = c.applicability;
        const kind = result.kind, adopted = result.adopted_channel;
        const selected = { ...choices, ccf_version:result.ccf_version, year:result.year };
        const controls = el("div", null, "ce-controls");
        if (reload && result.catalogs?.length > 1) {
            select(controls,"CCF 目录版本",result.catalogs.map(c => [c.version,
                c.name + (c.version.includes("public-copy") ? " · 早期副本" : " · 正式核对")]),
                result.ccf_version, v => reload({...selected,ccf_version:v}));
        }
        if (reload && kind === "journal") {
            const years = new Set([adopted.year,result.year,...Object.values(result.journals)
                .flatMap(s => s.versions.map(v => v.year))].filter(Boolean));
            const options = [...years].sort((a,b) => b-a).map(y => [String(y),y === adopted.year ? y+"（发表年）" : String(y)]);
            if (!adopted.year) options.unshift(["","发表年未知"]);
            select(controls,"期刊评价年份",options,result.year,
                v => reload({ccf_version:result.ccf_version,year:v}));
        }
        const channel = el("section", null, "ce-channel");
        channel.append(el("h4", kind === "conference" ? "会议场所与本篇类型" : kind === "journal" ? "期刊与目录" : "版本与适用范围"),
            el("p", [adopted.venue,adopted.year].filter(Boolean).join(" · ")),
            el("strong", (entry ? (kind === "conference" ? "场所 " : "期刊 ") : "") + c.label));
        if (entry) {
            channel.append(el("p", "CCF 第七版 · " + (entry.scope || catalog.scope) + " · 第 " + entry.page + " 页" +
                (entry.number ? "第 " + entry.number + " 项" : ""), "ce-meta"),
                el("p", entry.name + (entry.acronym ? " ("+entry.acronym+")" : "")));
        }
        if (eligibility && kind === "conference") {
            const notice = el("div", null, "ce-eligibility");
            notice.append(el("strong","本篇 · "+eligibility.label));
            if (eligibility.evidence) {
                const proof = eligibility.evidence;
                notice.append(el("p",proof.basis));
                for (const s of proof.sources) link(notice,s.url,s.label);
                if (proof.checked) notice.append(el("small","作品类型核对于 "+proof.checked));
            } else if (eligibility.status === "review") {
                notice.append(el("p","书目标为会议论文，仍需查对应年份的主会论文集。场所类别不能直接用于这篇文章。"));
            }
            channel.append(notice);
        }
        if (kind === "preprint") channel.append(el("p","预印本不能套用正式发表版本的类别与分区。"));
        if (result.linked_formal_version) channel.append(el("p","此处评价关联的正式版本。已上传的预印本和引用仍保留原页码。"));
        if (catalog) {
            const official = catalog.official_verified;
            if (official) link(channel,catalog.source_url+(entry ? "#page="+entry.page : ""),"查看 CCF 第七版正式目录"+(entry ? " · 第 "+entry.page+" 页" : ""));
            else link(channel,catalog.copy_url,"查看当时使用的公开副本");
            link(channel,catalog.official_notice_url,"CCF 发布说明、长文范围与附件入口");
            const refs = el("details");
            refs.append(el("summary","目录范围、匹配依据与版本"),el("p",result.scope_notice),el("p",catalog.version_basis),
                el("p","发布日期 "+catalog.publication_date+" · 核对 "+String(catalog.retrieved_at).slice(0,10),"ce-meta"));
            if (entry) {
                refs.append(el("p",c.basis));
                if (entry.category_difference) refs.append(el("p",entry.category_difference+"。以第七版正式附件为准。"));
                if (entry.alias_basis) refs.append(el("p",entry.alias_basis));
                link(refs,entry.alias_url,"别名核对依据");
                link(refs,entry.identifier_url,"渠道标识依据");
                link(refs,entry.category_url,"对照分类网页");
            }
            refs.append(el("p","目录评价发表渠道，论文质量和研究结论还需读原文判断。"));
            channel.append(refs);
        }
        host.append(channel);
        if (controls.childNodes.length) host.append(controls);
        if (kind !== "journal") {
            host.append(el("p",kind === "unknown" ? "发表类型待核对，暂不评定期刊收录与分区。" :
                "SCIE、JCR JIF 和中科院期刊分区均不适用。","ce-meta"));
            return;
        }
        for (const [key,title,level,param] of measures) {
            const data = result.journals[key], section = el("section",null,"ce-metric");
            const rows = data.rows.filter(r => r.subject_level === level);
            section.append(el("h4",title+" · "+(result.year || "年份未知")));
            const available = data.versions.filter(v => v.year === result.year);
            if (reload && available.length && level !== "minor") {
                select(section,key === "CAS" ? "中科院数据版本" : title+"版本",
                    [["","按年度核对"],...available.map(v => [v.version,v.version])],
                    choices[param] || "",v => reload({...selected,[param]:v}));
            }
            if (!rows.length) {
                const reason = data.status === "verified" ? "该年度版本缺少此层级的学科记录" : data.gap || data.label;
                section.append(el("p",reason+"。","ce-meta"));
            }
            for (const row of rows) {
                section.append(el("p",row.subject+" · "+resultText(row)),el("small",row.year+" · "+row.version+" · "+row.source_name));
                link(section,row.source_url,"查看数据出处");
            }
            link(section,data.official_url,"到"+({SCIE:" Master Journal List",JCR_JIF:" JCR",CAS:"中科院分区表"}[key])+" 核对");
            host.append(section);
        }
    }
    const params = choices => new URLSearchParams(Object.entries(choices).filter(([,v]) => v!=null && v!==""));
    return {render, summary, params};
})();
