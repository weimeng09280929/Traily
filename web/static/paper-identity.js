/* Project-local identity choices. Reading snapshots continue to use the uploaded paper. */
window.SRA_PAPER_IDENTITY = (() => {
    const states = {unqueried:'尚未查询',querying:'正在核验',matched:'已自动匹配',review:'需要确认',
        confirmed:'用户已确认',corrected:'用户已更正',rejected:'已拒绝全部候选',
        not_found:'查询完成但未找到',unavailable:'服务暂时不可用'};
    const node = (tag, text) => {const n=document.createElement(tag); if(text)n.textContent=text;return n;};
    const types = {'journal-article':'期刊论文','proceedings-article':'会议论文',
        'book-chapter':'书籍章节','posted-content':'发布内容或预印本（需核对）',
        'article':'论文（来源未区分期刊或会议）','preprint':'预印本'};
    const describeType = type => types[type] || type || '类型待核验';
    const apiBase = window.SRA_API_BASE || '';
    async function open(project, paper, onSaved) {
        const endpoint='/api/projects/'+encodeURIComponent(project)+'/papers/'+encodeURIComponent(paper.paper_id)+'/identity';
        const dialog=node('dialog');dialog.setAttribute('aria-label','论文身份与发表出处');
        dialog.style.cssText='width:min(760px,90vw);max-height:85vh;overflow:auto;padding:24px;border:1px solid var(--color-border-strong);border-radius:14px;background:var(--color-surface);color:var(--color-text);font:inherit;line-height:1.6';
        const title=node('h2','论文身份与发表出处'), body=node('div'), feedback=node('p');
        const close=node('button','关闭');close.className='btn btn-secondary btn-sm';close.onclick=()=>dialog.close();
        dialog.append(title,close,feedback,body);document.body.append(dialog);
        let timer, data, busy=false;
        dialog.addEventListener('close',()=>{clearTimeout(timer);dialog.remove();},{once:true});
        dialog.showModal();
        async function request(url, options) {
            const r=await fetch(apiBase+url,options), value=await r.json();
            if(!r.ok)throw Error(typeof value.detail==='string'?value.detail:'请求失败，请重新打开核对');
            return value;
        }
        function field(parent,label,value){parent.append(node('p',label+' · '+(Array.isArray(value)?value.join('、'):value || '未知')));}
        function record(parent,r) {
            field(parent,'规范题名',r.title);field(parent,'作者（原顺序）',r.authors);
            field(parent,'发表年份',r.year);field(parent,'期刊或会议全称',r.venue);
            field(parent,'作品类型',describeType(r.work_type));field(parent,'DOI',r.doi);
            field(parent,'元数据提供方',r.provider);field(parent,'查询时间',r.queried_at);
            const identifiers=node('details');identifiers.append(node('summary','渠道标识与版本关系'));
            const labels={issn:'ISSN',issn_types:'印刷版与电子版 ISSN',issn_l:'ISSN-L',
                orcids:'作者 ORCID（与作者顺序对应）',openalex_id:'OpenAlex Work ID',source_id:'渠道来源 ID',source_type:'渠道类型',relations:'来源记录的版本关系'};
            for(const [key,label] of Object.entries(labels)) {
                const value=r[key];
                if(value && (typeof value!=='object' || Object.values(value).some(Boolean)))
                    field(identifiers,label,typeof value==='object'?JSON.stringify(value):value);
            }
            parent.append(identifiers);
            if(r.source_url && /^https?:\/\//.test(r.source_url)){
                const link=node('a','打开提供方原始记录');link.href=r.source_url;link.target='_blank';link.rel='noopener noreferrer';parent.append(link);
            }
            for(const reason of r.reasons || [])parent.append(node('p',reason));
            for(const conflict of r.conflicts || [])parent.append(node('p','需核对 · '+conflict));
        }
        function renderEvaluation(result, host, choices={}) {
            const component=window.SRA_CHANNEL_EVALUATION;
            component.render(host,result,async next=>{
                const ticket=Symbol();host.ticket=ticket;
                try {
                    const url=endpoint.replace(/identity$/, 'channel-evaluation')+'?'+component.params(next);
                    const actual=await request(url);
                    if(host.isConnected && host.ticket===ticket)renderEvaluation(actual,host,next);
                }catch(e){feedback.textContent=e.message;}
            },choices);
        }
        async function decide(payload) {
            if(busy)return;
            busy=true;
            try{
                await request(endpoint,{method:'PUT',headers:{'Content-Type':'application/json'},
                    body:JSON.stringify({revision:data.revision,...payload})});
                feedback.textContent='选择已保存。原文件与阅读引用仍保留。';
                await load();
                onSaved?.();
                window.dispatchEvent(new CustomEvent('sra:papers-changed',{detail:{projectId:project}}));
            }catch(e){feedback.textContent=e.message;}finally{busy=false;}
        }
        async function load(){
            try{
                data=await request(endpoint);body.replaceChildren();
                body.append(node('h3',data.status_label));
                const uploaded=node('section');uploaded.append(node('h3',paper.bibliographic_only?'检索时的书目':'项目原始材料'));
                field(uploaded,'文件名',data.local.filename);field(uploaded,'从文件或材料取得的题名',data.local.title);
                field(uploaded,'题名依据',data.local.title_source);field(uploaded,'文件或原记录中的作者',data.local.authors);
                field(uploaded,'文件版本',data.local.version==='preprint'?'预印本':'尚无法判定');
                field(uploaded,'arXiv 标识',data.local.arxiv_id);
                for(const clue of data.local.doi_clues || [])field(uploaded,'第 1 页 DOI 线索（需核对）',clue.text);
                uploaded.append(node('p',data.local.notice));
                if(paper.pdf_path || paper.has_uploaded_pdf){
                    const pdf=node('a','打开上传原文');pdf.href=apiBase+'/api/projects/'+encodeURIComponent(project)+'/papers/'+encodeURIComponent(paper.paper_id)+'/pdf';pdf.target='_blank';uploaded.append(pdf);
                }
                body.append(uploaded);
                const evaluation=node('section');body.append(evaluation);
                await renderEvaluation(data.channel_evaluation,evaluation);
                if(data.history?.length){
                    const versions=node('details');versions.append(node('summary','查看历次采用的出处（'+data.history.length+'）'));
                    for(const previous of data.history.slice().reverse()){
                        const item=node('details');item.append(node('summary','历史版本 '+previous.revision+' · '+(previous.record.venue||'出处待核对')));
                        record(item,previous.record);
                        const history=node('div');
                        if(previous.evaluation)window.SRA_CHANNEL_EVALUATION.render(history,previous.evaluation);
                        else history.textContent='旧记录未保存当时的评价，仅可回查采用的书目。';
                        item.append(history);versions.append(item);
                    }
                    body.append(versions);
                }
                body.append(node('h3','当前采用的书目记录'));
                if(data.adopted)record(body,data.adopted);else body.append(node('p','尚未采用记录'));
                if(data.local.version==='preprint'&&data.adopted)body.append(node('p','以上为用户关联的外部书目记录。上传预印本及其原页码保持独立。'));
                const query=node('button',data.status==='querying'?'正在核验':'查询或刷新外部书目');
                query.className='btn btn-secondary';query.disabled=data.status==='querying';
                query.onclick=async()=>{
                    query.disabled=true;
                    try{await request(endpoint+'/query',{method:'POST'});
                        feedback.textContent='只发送 DOI、题名等书目线索。可关闭窗口继续阅读。';
                        clearTimeout(timer);timer=setTimeout(load,1000);
                    }catch(e){feedback.textContent=e.message;query.disabled=false;}
                };
                body.append(query,node('p','刷新仅更新候选，已确认或手动更正的记录继续保留。'));
                for(const error of data.errors || [])body.append(node('p',error));
                body.append(node('h3','可核对候选'));
                for(const r of data.candidates){
                    const box=node('details');box.append(node('summary',r.title+' · '+(r.venue||'出处未知')+' · '+r.provider));
                    record(box,r);
                    const use=node('button','确认关联这条记录');use.className='btn btn-secondary';use.onclick=()=>decide({action:'confirm',candidate_id:r.candidate_id});box.append(use);body.append(box);
                }
                const reject=node('button','拒绝全部候选');reject.className='btn btn-secondary';reject.onclick=()=>decide({action:'reject'});body.append(reject);
                const form=node('form');form.append(node('h3','手动更正（标记为用户提供）'));
                const inputs={};
                for(const [key,label] of Object.entries({title:'题名',authors:'作者，每行一位，保留顺序',year:'年份',venue:'期刊或会议全称',work_type:'类型，如 journal-article / proceedings-article / preprint',doi:'DOI'})){
                    const l=node('label',label), input=node(key==='authors'?'textarea':'input');
                    input.name=key;input.style.cssText='display:block;width:100%;margin:6px 0 12px';
                    const value=(data.adopted || {})[key] || (key==='title'?data.local.title:'');
                    input.value=Array.isArray(value)?value.join('\n'):value;input.maxLength=key==='title'||key==='venue'?1000:300;
                    if(key==='title')input.required=true;inputs[key]=input;l.append(input);form.append(l);
                }
                const submit=node('button','保存手动更正');submit.type='submit';submit.className='btn';form.append(submit);
                form.onsubmit=e=>{e.preventDefault();const correction={};
                    for(const [key,input] of Object.entries(inputs))correction[key]=input.value.trim();
                    correction.authors=correction.authors.split('\n').map(s=>s.trim()).filter(Boolean);
                    correction.year=correction.year?Number(correction.year):null;
                    decide({action:'correct',correction});
                };
                body.append(form);
                if(data.status==='querying')timer=setTimeout(load,1500);
            }catch(e){feedback.textContent=e.message;}
        }
        await load();
    }
    function attach(item, project, paper, onSaved) {
        const summary=node('p',(states[paper.identity_status]||'尚未查询')+' · '+describeType(paper.identity_type));
        if(paper.channel_evaluation_summary)item.append(node('p',paper.channel_evaluation_summary));
        const button=node('button','身份与发表出处');button.type='button';button.className='btn btn-secondary btn-sm';
        button.onclick=()=>open(project,paper,onSaved);item.append(summary,button);
    }
    return {attach};
})();
