/* Read-only projections of the current project sit beside immutable chat snapshots. */
window.SRA_DIRECTION_SOURCES = (() => {
    "use strict";
    const ce=window.SRA_CHANNEL_EVALUATION;
    const typeNames={journal:"期刊",conference:"会议",preprint:"预印本",unknown:"类型待核对"};
    const authors=work=>(work.authors || []).length>3 ? work.authors.slice(0,2).join("、")+" 等 "+work.authors.length+" 位作者" :
        (work.authors || []).join("、") || "作者待核对";
    const workLine=work=>[authors(work),work.year || "年份待核对",work.venue || "渠道待核对"].join(" · ");
    const day=iso=>String(iso || "").slice(0,10);
    const focusText=f=>(f.prefix?"…":"")+f.text+(f.suffix?"…":"");
    const versionOf=(c,live)=>{
        const raw=live?.record || c.work;
        const kind=typeNames[live?.kind || c.at_recommendation?.kind] || "类型待核对";
        if(kind==="预印本")return kind;
        return kind+(raw.location_version==="publishedVersion" ? " · 出版版本" : " · 版本待核对");
    };
    const safe=url=>/^https?:\/\/[^\s]+$/i.test(url || "");
    function mount(v,message,api) {
        const {E,button,request,current,path,exercise,textError}=api;
        const snap=message.direction_discovery, id=message.message_id, root=path(v,"/messages/"+encodeURIComponent(id));
        const historic=!!message.historical_project_context, writable=!historic && v.writable;
        const candidates=snap.candidates || [], teams=snap.teams || [], official=snap.official_challenges;
        const people=snap.reference_authors || [];
        const challenges=[...new Map(Object.values(official?.by_topic || {}).flat().map(c=>[c.id,c])).values()];
        const host=E("section","ds-evidence"), head=E("div","ch-question-selection ch-question-result ds-question");
        v.sourceViews??=new Map();
        if(!v.sourceViews.has(id))v.sourceViews.set(id,{
            year:"",venue:"",papers:new Set(),teams:new Set(),challenges:new Set(),reason:"",serial:0,
            forms:new Map(),checks:new Map(),expanded:null,compare:false,
        });
        const state=v.sourceViews.get(id);
        const available=()=>current(v) && host.isConnected;
        const get=c=>state.data?.papers?.[c.id];
        const visible=c=>get(c)?.record || c.work;
        const follow=snap.author_search;
        const title=follow?.question || snap.selected_question?.title || candidates[0]?.question || snap.practice?.title || snap.question ||
            snap.challenge_only?.[0]?.name || candidates[0]?.name || "这次查找的结果";
        head.append(E("h3","",title));
        if(follow){
            const from=E("div","ds-author-origin");
            from.append(E("strong","",follow.author.name+" · 本次作者检索"),
                E("span","ds-note",day(follow.checked_at)+" · "+(follow.author.id?.split("/").at(-1)||"身份待核对")),
                E("p","","起点论文 · "+follow.work.title),api.sourceLink(follow.work.source_url,"原始出处"));
            if(!historic)from.append(button("返回原论文",async()=>{
                if(!v.r.panel.hidden)api.panel(v,false,{restore:false});
                while(current(v)&&v.before&&!v.sourceViews.get(follow.message_id)?.available()){
                    const before=v.before;
                    await api.pageMessages(v,{earlier:true});
                    if(before===v.before)break;
                }
                if(current(v))v.sourceViews.get(follow.message_id)?.revealPaper(follow.candidate_id);
            },"ch-text-button"));
            head.append(from);
        }else {
            const hint=snap.selected_question?.explanation || candidates[0]?.explanation || snap.challenge_only?.[0]?.explanation;
            if(hint)head.append(E("p","ds-note",hint));
        }
        const dates=candidates[0]?.checked_at;
        const counts=E("div","ds-counts");
        const goBack=()=>{
            const target=v.sourceViews.get(id)?.head;
            if(!target?.isConnected)return;
            target.scrollIntoView({block:"start"});
            target.querySelector("button")?.focus({preventScroll:true});
        };
        state.head=head;
        state.revealPaper=key=>{
            if(!available())return;
            state.expanded=key;state.year="";state.venue="";
            showPapers();head.scrollIntoView({block:"start"});
            papers.querySelector(".ds-expanded .ds-title")?.focus({preventScroll:true});
        };
        const back=candidates.length || teams.length ? goBack : null;
        function shortcut(label,action,key){
            counts.append(action?sourceButton(label,action,"jump-"+key,"ds-jump"):E("span","",label));
        }
        shortcut(candidates.length+" 篇论文",candidates.length && (()=>{
            const active=papers.querySelector(".ds-expanded")?.dataset.work;
            openPaper(candidates.find(c=>c.id===active)||candidates[0],"read");
        }),"papers");
        for(const person of people)shortcut("参考作者 · "+person.name,()=>api.openDirectionTeam(v,message,person),person.id);
        if(teams.length || !people.length)shortcut(teams.length+" 个团队或项目"+(teams.length===1?" · "+teams[0].name:""),teams.length && (()=>{
            if(teams.length===1)api.openDirectionTeam(v,message,teams[0]);
            else support.querySelector(".ch-team-evidence").scrollIntoView({block:"start"});
        }),"teams");
        const single=challenges.length===1?challenges[0]:null;
        shortcut(official?.status==="pending"?"榜题核对中":single?.registration_label?single.topic_number+" · 可借鉴的历史需求":challenges.length+" 道相关榜题"+
            (single?" · "+single.topic_number+" · "+(single.event_status==="报名中"?"查看当前状态":single.event_status):""),
            challenges.length && (()=>{
                if(single)api.openChallenge(v,message,single,back);
                else support.querySelector(".ch-challenge-card").scrollIntoView({block:"center"});
            }),"challenges");
        if(dates)counts.append(E("span","",day(dates)+" 本次书目检索"));
        if(!follow)head.append(counts);
        const readingHint=c=>teams.find(t=>t.matched_ids?.includes(c.id))?.reading_hint;
        const papers=E("div","ds-papers"), support=E("div","ds-support"), saveBar=E("div","ds-save");
        const feedback=E("div","ds-feedback");feedback.setAttribute("role","status");
        host.append(head,papers,support,saveBar,feedback);
        state.redraw=redraw;
        state.refresh=refresh;
        state.available=available;

        function status(text,warning=false) {
            state.feedback=text;state.warning=warning;
            state.paintFeedback();
        }
        state.paintFeedback=()=>{
            feedback.classList.toggle("ch-warning",!!state.warning);
            feedback.textContent=state.feedback || "";
            if(state.loadError)feedback.append(E("span","",state.loadError),button("重读当前记录",()=>refresh(),"ch-text-button"));
        };
        function redraw() {
            const top=v.r.messages.scrollTop;
            const focused=host.contains(document.activeElement)?document.activeElement:null;
            const selection=focused?.matches(".ds-save textarea")?[focused.selectionStart,focused.selectionEnd]:null;
            showPapers();showSupport();showSave();state.paintFeedback();
            if(available()){
                v.r.messages.scrollTop=top;
                if(selection){
                    const replacement=host.querySelector(".ds-save textarea");
                    replacement?.focus({preventScroll:true});
                    replacement?.setSelectionRange(...selection);
                }
            }
        }
        async function refresh(onlyIfChanged=false) {
            if(historic || !v.cid)return;
            const ticket=++state.serial;
            let repaint=true;
            try {
                const data=await request(root+"/sources",{signal:v.reads.signal});
                if(!current(v) || ticket!==state.serial)return;
                if(onlyIfChanged && !state.loadError && JSON.stringify(data)===JSON.stringify(state.data)){
                    repaint=false;return;
                }
                state.data=data;state.loadError="";
                if(data.saved && !state.dirty) {
                    for(const key of ["papers","teams","challenges"])state[key]=new Set(data.saved.choices[key]);
                    state.reason=data.saved.reason;
                }
            }catch(e){
                if(e.name==="AbortError" || ticket!==state.serial)return;
                state.loadError="当前记录暂时无法读取，已保留推荐快照。";
            }finally{
                if(ticket===state.serial){state.loading=false;if(current(v)&&repaint)state.redraw();}
            }
        }
        function toggleSelection(group,object,label) {
            const wrapper=E("label","ds-check"), checkbox=E("input");
            checkbox.type="checkbox"; checkbox.setAttribute("aria-label","选择"+label);
            checkbox.checked=state[group].has(object.id);
            checkbox.disabled=!writable || state.saving || !!get(object)?.status?.includes("ambiguous");
            checkbox.onchange=()=>{
                state[group][checkbox.checked?"add":"delete"](object.id);
                state.dirty=true;
                if(state.papers.size!==2)state.compare=false;
                showSave();
                if(group==="papers"){
                    renderComparison();
                    for(const input of host.querySelectorAll(".ds-compare-btn"))input.disabled=state.papers.size!==2;
                }
            };
            wrapper.append(checkbox);return wrapper;
        }
        function sourceButton(text,fn,key,cls="ch-text-button"){
            const b=button(text,fn,cls);
            b.dataset.directionSource=id+":"+key;
            return b;
        }
        function filter(label,values,key,all) {
            const input=E("select");input.setAttribute("aria-label",label);input.add(new Option(all,""));
            for(const value of values)input.add(new Option(value,value));
            if(!values.includes(state[key]))state[key]="";
            input.value=state[key];
            input.onchange=()=>{
                state[key]=input.value;state.expanded=null;showPapers();
                papers.querySelector('[aria-label="'+label+'"]')?.focus({preventScroll:true});
            };
            return input;
        }
        const compareBox=E("section","ds-comparison");
        function renderComparison() {
            compareBox.replaceChildren();compareBox.hidden=!state.compare;
            const chosen=candidates.filter(c=>state.papers.has(c.id));
            if(!state.compare || chosen.length!==2)return;
            const heading=E("div","ds-line");
            heading.append(E("h4","","两篇论文并排比较"),button("收起比较",()=>{state.compare=false;renderComparison();},"ch-text-button"));
            compareBox.append(heading);
            const shared=chosen[0].question && chosen[0].question===chosen[1].question;
            if(shared)compareBox.append(E("p","ds-note","共同问题　"+chosen[0].question));
            for(const [label,value] of [
                ["论文",c=>visible(c).title],
                ["研究问题与摘要依据",c=>(shared?"":(c.question || title)+"　")+
                    (c.focus_excerpt ? "摘要原文　"+focusText(c.focus_excerpt) :
                    c.abstract ? "摘要未单独标出研究目的，建议结合题名核对。" : "仅有书目，具体研究问题待核对。")],
                ["可读范围",c=>get(c)?.reading.scope || c.scope || "仅书目与题名"],
                ["发表出处",c=>workLine(visible(c))+" · "+(get(c)?.evaluation ? ce.summary(get(c).evaluation) : "候选出处，待核对")],
                ["关联理由",c=>c.reason || c.explanation || "请查原文"],
                ["建议先看",c=>(c.role?c.role+" · ":"")+(c.next_read || c.advice)]
            ]){
                const pair=E("div","ds-pair");
                pair.append(E("p","",value(chosen[0])),E("p","",value(chosen[1])));
                compareBox.append(E("h5","",label),pair);
            }
            compareBox.append(E("small","","本地比较书目与阅读范围，不推断两篇研究的实验结论。"));
        }
        function showPapers() {
            papers.replaceChildren();
            if(follow && !candidates.length)return;
            const toolbar=E("div","ds-line ds-filters");
            toolbar.append(E("h4","","先读哪篇"));
            if(candidates.length) {
                const years=[...new Set(candidates.map(c=>String(visible(c).year || "年份待核对")))].sort().reverse();
                const venues=[...new Set(candidates.map(c=>visible(c).venue || "渠道待核对"))];
                toolbar.append(filter("按年份筛选",years,"year","全部年份"),filter("按渠道筛选",venues,"venue","全部渠道"));
            }
            papers.append(toolbar);
            const filtered=candidates.filter(c=>(!state.year || String(visible(c).year || "年份待核对")===state.year)
                && (!state.venue || (visible(c).venue || "渠道待核对")===state.venue));
            if(!filtered.length) {
                papers.append(E("p","ds-note",candidates.length?"没有同时符合这两个条件的论文。":"本轮没有可核对的相关书目。"));
                if(candidates.length)papers.append(button("清除筛选",()=>{state.year="";state.venue="";showPapers();},"ch-text-button"));
            }
            const unfolded=filtered.find(c=>c.id===state.expanded) || filtered[0];
            for(const c of filtered) {
                const live=get(c), display=visible(c), active=c===unfolded;
                const row=E("article","ch-direction-card ds-paper"+(active?" ds-expanded":""));
                row.dataset.work=c.id;
                const top=E("div","ds-top");
                if(writable)top.append(toggleSelection("papers",c,"论文 "+display.title));
                const name=button(display.title,()=>{
                    if(active)return;
                    state.expanded=c.id;showPapers();
                    const target=papers.querySelector('[data-work="'+c.id+'"] .ds-title');
                    target.focus({preventScroll:true});target.scrollIntoView({block:"nearest"});
                },"ds-title");
                name.setAttribute("aria-expanded",String(active));top.append(name);
                row.append(top);
                if(!active) {
                    row.append(E("p","ds-sub",[c.role,display.year,display.venue,live?.status==="corrected"?"已更正":live?.evaluation?"已核对":""].filter(Boolean).join(" · ")));
                    papers.append(row);continue;
                }
                if(!snap.selected_question && c.question && c.question!==title) row.append(E("strong","ds-alt-question",c.question));
                row.append(E("p","ds-meta",workLine(display)));
                if(follow){
                    const idx=c.authors.findIndex(a=>a.id===follow.author.id);
                    if(idx>=0)row.append(E("p","ds-note","所选作者在本篇排第 "+(idx+1)+" 位 · "+c.authors[idx].name),
                        api.sourceLink(c.work.relation_url,"核对本篇 OpenAlex 署名"));
                }
                const summary=E("div","ds-versions");
                summary.append(E("span","ds-role",c.role || "相关书目"),
                    E("span","",versionOf(c,live)),E("span","",live?.reading?.scope || c.scope || "仅书目与题名"));
                if(live?.paper_id)summary.append(E("span","ds-added","已在文献库"));
                if(live?.reading?.read_status)summary.append(E("span","",live.reading.read_status));
                row.append(summary);
                const grading=E("div","ds-grade");
                const evaluated=live?.evaluation || (!live && historic ? c.at_recommendation?.evaluation : null);
                if(evaluated) {
                    grading.append(E("strong","",(historic?"推荐时":live.status_label)+" · "+ce.summary(evaluated)));
                }else if(live?.status==="ambiguous"){
                    grading.append(E("span","",live.reason));
                }else {
                    const prefix=live?.record?live.status_label+" · ":"候选出处 · ";
                    grading.append(E("span","",live?.reason ? prefix+live.reason :
                        historic?"推荐时待确认":state.loadError?"当前状态未知":"正在核对项目书目…"));
                }
                grading.append(sourceButton("查发表依据",()=>openPaper(c,"evidence"),c.id+":evidence"));
                row.append(grading);
                const why=E("p","ds-why");
                const intro=readingHint(c) || (c.name==="图文内容安全" && c.next_read ?
                    (c.scope?.includes("摘要")?"从摘要核对图文如何一起用于识别有害表达。":"从题名看，这篇涉及图文风险识别。")+c.next_read : c.reason);
                why.append(E("strong","","为什么相关　"),document.createTextNode(intro || c.explanation || "题名与主题相关，请打开原始出处核对。"));
                row.append(why);
                if(follow && c.next_read && !intro?.includes(c.next_read))row.append(E("p","ds-note",c.next_read));
                const actions=E("div","ds-actions");
                actions.append(sourceButton("接着看这篇",()=>openPaper(c,"read"),c.id+":read","btn ch-card-primary"),
                    sourceButton("看谁还在做",()=>openPaper(c,"people"),c.id+":people"));
                row.append(actions);
                if(c.figure) row.append(api.figurePreview(v,message,c));
                papers.append(row);
            }
            if(candidates.length>1 && writable){
                const compare=button("比较两篇论文",()=>{
                    state.compare=true;renderComparison();compareBox.scrollIntoView({block:"nearest"});
                },"btn btn-secondary ds-compare-btn");
                compare.disabled=state.papers.size!==2;
                const tools=E("div","ds-compare-tools");
                tools.append(compare,E("small","","勾选两篇可并排比较，筛选会保留勾选。"));
                papers.append(tools,compareBox);renderComparison();
            }
        }
        function showSupport() {
            support.replaceChildren();
            if(follow)return;
            const teamBox=E("section","ds-section ch-team-evidence");
            teamBox.append(E("h4","","谁在研究"));
            for(const person of people)teamBox.append(sourceButton("参考作者 · "+person.name,
                ()=>api.openDirectionTeam(v,message,person),person.id),E("p","ds-note",person.publication));
            if(!teams.length)teamBox.append(E("p","ds-note","暂无可核验的团队作品。作者署名不等于团队归属。"));
            for(const team of teams){
                const line=E("div","ds-line");
                if(writable)line.append(toggleSelection("teams",team,"团队 "+team.name));
                line.append(E("strong","",team.name),sourceButton("查看团队作品依据",()=>api.openDirectionTeam(v,message,team),team.id));
                teamBox.append(line,E("p","ds-note",team.reason));
                if(!team.reading_hint)teamBox.append(E("p","",team.publication));
            }
            support.append(teamBox);
            const challengeBox=E("section","ds-section");
            challengeBox.append(E("h4","","哪里提出过类似需求"));
            for(const item of challenges){
                const live=state.data?.challenge_status?.[item.id];
                const currentStatus=live || (item.event_status==="报名中"?"历史状态，需重新核对":item.event_status);
                const card=api.challengeCard(v,message,item,back);
                card.querySelector(".ch-challenge-badge").textContent=currentStatus;
                if(writable)card.prepend(toggleSelection("challenges",item,"榜题 "+item.name));
                challengeBox.append(card);
            }
            const note=official?.status==="pending" ? api.challengeProgress(v,message) :
                official ? api.challengeStatus(official) : "这条历史消息没有新的榜题核验记录。";
            challengeBox.append(E("p","ds-note"+(official?.status==="pending"?"":" ch-challenge-status"),note));
            support.append(challengeBox);
            if(exercise) {
                const practice=E("div","ds-practice");
                practice.append(E("h4","","用原文试着对照"),E("p","",snap.practice.reading.title),
                    E("p","ds-note",snap.practice.reading.description),exercise.start,exercise.read);
                support.append(practice);
            }
            const advice=snap.selected_question?.advice || candidates[0]?.advice || snap.challenge_only?.[0]?.advice;
            if(advice)support.append(E("p","ds-note ds-next","下一步可以做什么　"+advice));
        }
        function showSave() {
            saveBar.replaceChildren(); if(!writable)return;
            const saved=state.data?.saved;
            const total=state.papers.size+state.teams.size+state.challenges.size;
            if(!candidates.length&&!teams.length&&!challenges.length)return;
            const tools=E("div","ds-line");
            const save=button(state.saving?"正在保存…":"保存所选资料",saveAll);
            save.disabled=!state.data || state.saving || (!total && !saved);
            tools.append(save,E("span","ds-note","已选 "+state.papers.size+" 篇论文"+(follow?"":"、"+state.teams.size+" 个团队、"+state.challenges.size+" 道榜题")));
            const label=E("label","ds-reason"), input=E("textarea");
            input.rows=1;input.placeholder="例如，先比较这两篇的数据范围";input.maxLength=1000;input.value=state.reason;
            input.disabled=!!state.saving;input.oninput=()=>{state.reason=input.value;state.dirty=true;};
            label.append(E("span","","我选择这些资料的理由（选填）"),input);
            saveBar.append(label,tools,E("p","ds-note",follow?"保存所选论文到文献库，不自动关注作者。":"论文加入文献库，团队保留为来源，榜题存为项目需求。保存不会关注、报名或采纳题目。取消勾选只更新选择，不删除文献或需求。"));
            if(saved){
                const box=E("details","ds-saved");
                const n=Object.values(saved.choices).reduce((a,b)=>a+b.length,0);
                box.append(E("summary","",day(saved.saved_at)+" 已保存 "+n+" 条资料 · 查看保存时的依据"));
                if(saved.reason)box.append(E("p","",saved.reason));
                for(const p of saved.papers)box.append(E("h5","",p.work.title),E("p","ds-note",p.at_save.evaluation ?
                    ce.summary(p.at_save.evaluation) : p.at_save.reason || "保存时待核对"),E("p","",p.next_read || p.reason));
                for(const t of saved.teams)box.append(api.sourceLink(t.source_url,t.name+" · "+t.publication));
                for(const q of saved.challenges)box.append(api.sourceLink(q.homepage,q.name+" · 保存时"+q.event_status));
                saveBar.append(box);
            }
        }
        async function sync(changed) {
            const jobs=[...v.sourceViews.entries()].filter(([key,value])=>key===id || value.available() &&
                changed.some(i=>Object.hasOwn(value.data?.papers || {},i))).map(([,value])=>value.refresh());
            await Promise.all(jobs);
        }
        async function saveAll() {
            if(state.saving || !state.data)return;
            state.saving=true;redraw();
            try{
                const data=await request(root+"/sources",{method:"PUT",body:{revision:state.data.saved?.revision || 0,
                    papers:[...state.papers],teams:[...state.teams],challenges:[...state.challenges],reason:state.reason}});
                if(!current(v))return;
                state.dirty=false;
                state.data.saved=data;
                status(data.repeated ? "项目已保存相同的选择，没有重复入库。" : "已保存到当前项目。重开这条消息可继续核对。");
                await sync([...state.papers]);await api.refreshMaterials(v);
            }catch(e){status(textError(e)+" 已保留当前选择和理由。",true);}
            finally{state.saving=false;if(current(v))state.redraw();}
        }

        function openPaper(c,mode) {
            if(!current(v))return;
            const source=api.openDirectionSource(v,mode==="people"?"作者与研究团队":mode==="read"?"接着读论文":"论文发表依据");
            api.activateDirectionSource(v,message,c,"paper");
            const wrap=E("div","ds-detail"), tabs=E("nav","ds-tabs"), body=E("div","ds-body");
            const feedback=E("p","ds-feedback"); feedback.setAttribute("role","status");
            source.replaceChildren(wrap);wrap.append(tabs,feedback,body);
            const active=()=>current(v) && wrap.isConnected && !source.hidden && !v.r.panel.hidden;
            const endpoint=root+"/directions/"+encodeURIComponent(c.id)+"/identity";
            const labels={evidence:"发表依据",read:"阅读",people:"作者与团队"};
            let showing=mode, seq=0, detail, busy=false;
            function alert(text,warn=false) {
                feedback.textContent=text;feedback.classList.toggle("ch-warning",warn);
            }
            function addLink(to,url,text) {if(safe(url))to.append(api.sourceLink(url,text));}
            function box(parent,label,expanded=false) {
                const section=E("details","ds-fold");section.open=expanded;
                section.append(E("summary","",label));parent.append(section);return section;
            }
            function origins(parent) {
                const work=c.work;
                addLink(parent,work.source_url,"打开原始论文出处");
                addLink(parent,work.relation_url,"核对 "+work.provider+" 作品与署名");
                if(work.preprint_doi) {
                    parent.append(E("p","ds-note","该记录另有 arXiv DOI，只用于预印本。正式版按论文集页面核对。"));
                    addLink(parent,"https://doi.org/"+encodeURI(work.preprint_doi),"另看预印本 · "+work.preprint_doi);
                }
            }
            function libraryAction(parent){
                if(!writable || get(c)?.status==="ambiguous")return;
                const add=button("加入文献库",async()=>{
                    if(add.disabled)return;
                    add.disabled=true;
                    try{
                        const r=await request(root+"/directions/"+encodeURIComponent(c.id)+"/save",{method:"POST"});
                        await sync([c.id]);
                        if(!current(v))return;
                        await api.refreshMaterials(v);
                        if(active())alert(r.already_added?"文献库已有这篇论文，已复用原记录。":"已加入本项目文献库，选择理由和其他线索可在对话中一起保存。");
                    }catch(e){if(active())alert(textError(e),true);}
                    finally{add.disabled=false;}
                },"ch-text-button");
                parent.append(add);
            }
            function sourceDifferences(parent){
                if(!detail.candidates.some(r=>r.conflicts?.length))return;
                const rows=E("section","ds-differences");
                rows.append(E("h4","","各来源怎样记录"));
                const seen=new Set();
                for(const w of detail.candidates){
                    const key=JSON.stringify([w.provider,w.title,w.doi,w.year,w.venue,w.authors]);
                    if(seen.has(key))continue;
                    seen.add(key);
                    const line=E("div");
                    line.append(E("strong","",[w.provider,w.year || "年份未知"].join(" · ")),
                        E("p","",[w.authors?.[0] || "第一作者未知",w.venue || "渠道未知"].join(" · ")));
                    if(w.title!==c.work.title)line.append(E("p","",w.title));
                    addLink(line,w.provider==="OpenAlex" && w.openalex_id || w.relation_url || w.source_url,"打开 "+w.provider+" 记录");
                    rows.append(line);
                }
                rows.append(E("p","ds-note","请核对原刊或正式论文集。可在下方查看完整署名，选择对应的记录或更正书目。"));
                parent.append(rows);
            }
            function record(parent,work) {
                parent.append(E("strong","",work.title),E("p","",(work.authors || []).join("、") || "作者待核实"),
                    E("p","",[work.venue || "渠道待核对",work.year,work.provider,work.work_type].filter(Boolean).join(" · ")));
                if(work.doi)addLink(parent,"https://doi.org/"+encodeURI(work.doi),"DOI "+work.doi);
                if(work.source_url && work.source_url!==c.work.source_url)addLink(parent,work.source_url,"打开该条元数据");
                if(work.raw_venue)parent.append(E("p","ds-note","原始渠道名　"+work.raw_venue));
                if(work.source_id)addLink(parent,work.source_id,"渠道标识 "+work.source_id.split("/").at(-1));
                if(work.issn?.length)parent.append(E("p","ds-note","ISSN "+work.issn.join(" / ")));
                for(const why of work.reasons || [])parent.append(E("p","ds-note",why));
                for(const conflict of work.conflicts || [])parent.append(E("p","ch-warning",conflict));
            }
            function historyBox(to) {
                const versions=detail?.history || [], saved=state.data?.saved?.papers?.find(p=>p.id===c.id);
                const h=box(to,"推荐快照与核对历史"+(versions.length?"（"+versions.length+" 次旧记录）":""));
                h.dataset.history=c.id;
                const original=c.at_recommendation;
                h.append(E("h4","","推荐时 · "+day(c.checked_at)));
                record(h,c.work);origins(h);
                h.append(E("p","",c.reason),E("p","ds-note",c.ranking),E("p","ds-note",original?.scope || c.scope));
                if(original?.evaluation)ce.render(h.appendChild(E("div")),original.evaluation);
                else h.append(E("p","ds-note",original?.reason || "当时未保存正式评价。"));
                if(saved?.at_save) {
                    const f=box(h,"保存资料时 · "+day(state.data.saved.saved_at));
                    ce.render(f.appendChild(E("div")),saved.at_save.evaluation);
                }
                for (const previous of versions.slice().reverse()){
                    const a=box(h,"历史版本 "+previous.revision+" · "+(previous.record.venue || "渠道待核对"));
                    a.append(E("p","ds-note","当时采用 · "+day(previous.decided_at)));
                    record(a,previous.record);
                    if(previous.evaluation)a.append(E("h4","ds-historical","历史版本 "+previous.revision+" 的评价 · "+day(previous.decided_at)));
                    if(previous.evaluation)ce.render(a.appendChild(E("div")),previous.evaluation);
                    else a.append(E("p","ds-note","旧记录未保存当时的评价，仅可回查采用的书目。"));
                }
            }
            function showRead() {
                const reading=get(c)?.reading;
                body.append(E("h3","",visible(c).title),E("p","ds-meta",workLine(visible(c))),E("h4","","先从哪里读"),
                    E("p","",readingHint(c) || c.next_read || c.advice),E("p","ds-note",c.reason));
                if(get(c)?.status==="corrected")body.append(E("p","ds-note","下方摘要、关联理由和出处来自推荐时的书目，发表信息以本次更正为准。"));
                if(reading?.has_pdf){
                    const area=E("section","ds-pdf");
                    area.append(E("strong","",reading.scope+" · "+reading.read_status),E("p","",reading.title),
                        E("p","ds-note","原件版本 "+reading.version.slice(0,12)+(reading.last_read?" · 记录于 "+day(reading.last_read):"")),
                        button("打开已绑定 PDF",()=>api.openOriginal(v,reading.pdf_id,{pdf_version:reading.version,title:reading.title})));
                    body.append(area);
                }
                if(reading?.notice)body.append(E("p","ch-warning",reading.notice));
                if(c.abstract){
                    const excerpt=E("p","ds-abstract"),phrase=c.focus_excerpt?.text;
                    const pos=phrase?c.abstract.indexOf(phrase):-1;
                    if(pos>=0)excerpt.append(c.abstract.slice(0,pos),E("mark","",phrase),c.abstract.slice(pos+phrase.length));
                    else excerpt.textContent=c.abstract;
                    if(c.truncated)excerpt.append("…");
                    body.append(E("h4","",c.work.provider+(c.truncated?" 摘要节选":" 公开摘要")),excerpt);
                    for(const fragment of c.abstract_evidence || [])body.append(E("p","ds-abstract","…"+fragment+"…"));
                }else body.append(E("p","ds-note","当前书目未提供摘要。可从原始出处寻找摘要和正文。"));
                origins(body);
                if(c.figure)body.append(api.figurePreview(v,message,c));
                else body.append(E("p","ds-note","暂未收录可展示的论文图，可到原始出处查看。"));
                libraryAction(body);
            }
            function showPeople(){
                const author=c.author;
                body.append(E("h3","",c.work.title),E("p","ds-meta",[c.work.year,c.work.venue,"本次书目检索",day(c.checked_at)].filter(Boolean).join(" · ")),
                    E("h4","","作者身份依据 · 推荐时的作品署名"),E("p","ds-note","按原署名顺序。点击查找时仅发送作者 ID 和可用的公开主题词，再按当前问题筛选。"));
                const authors=c.authors?.length?c.authors:(c.work.authors || []).map(name=>({name}));
                const more=E("details","ds-fold");
                more.append(E("summary","","其余 "+Math.max(0,authors.length-3)+" 位作者"));
                authors.forEach((a,i)=>{
                    const row=E("section","ds-author");
                    row.append(E("strong","",(i+1)+". "+a.name),
                        E("p","ds-note","本篇署名单位 · "+(a.institutions?.join("、")||"来源未列明")));
                    const links=E("div","ds-line");
                    if(a.id)addLink(links,a.id,"OpenAlex · "+a.id.split("/").at(-1));
                    else links.append(E("span","ds-note","OpenAlex 身份待核对"));
                    if(a.orcid)addLink(links,a.orcid,"ORCID");
                    else links.append(E("span","ds-note","ORCID 未提供"));
                    row.append(links);
                    if(writable && a.id && c.search_topic){
                        const find=button("查这位作者的相关论文",()=>{
                            if(!active() || v.busy || v.remoteBusy || v.pending){
                                alert("请等当前消息完成后再查找。",true);return;
                            }
                            api.panel(v,false);
                            api.firstSend(v,"查找 "+a.name+" 在当前问题上的其他论文",{standaloneReply:true,
                                authorSelection:{message_id:id,candidate_id:c.id,author_index:i}});
                        },"ch-text-button");
                        row.append(find);
                    }
                    (i<3?body:more).append(row);
                });
                if(authors.length>3)body.append(more);
                if(!c.authors?.length && author){
                    body.append(E("p","",c.work.relation_excerpt));
                    if(author.institutions?.length)body.append(E("p","",author.name+" 在这篇作品的署名单位为 "+author.institutions.join("、")));
                    if(author.registry!=="Crossref 署名")addLink(body,author.id,author.registry+" 作者记录 · "+author.name);
                    if(author.orcid && author.orcid!==author.id)addLink(body,author.orcid,"ORCID 作者标识");
                }
                origins(body);
                libraryAction(body);
                for(const person of people)if(person.matched_ids.includes(c.id))
                    body.append(button("核对共同作者 · "+person.name,()=>api.openDirectionTeam(v,message,person)));
                body.append(E("h4","","与当前问题相关的研究项目"));
                if(!teams.length)body.append(E("p","ds-note","当前来源尚无可核验的关联团队。可从上方署名和作品继续查找。"));
                for(const team of teams){
                    const listed=team.matched_ids?.includes(c.id) ?? team.work_keys?.includes("doi:"+(c.work.doi || "").toLowerCase());
                    const row=E("div","ds-team");
                    row.append(E("strong","",team.name),E("p","",team.publication),E("p","",team.reason),
                        E("p","ds-note",listed?"本次命中项目相关论文。":"这是独立的主题线索，尚无证据证明该论文作者属于这个团队。"),
                        button("查看团队作品依据",()=>api.openDirectionTeam(v,message,team)));
                    body.append(row);
                }
            }
            function correctionForm(to) {
                const area=box(to,"更正发表出处");
                const form=E("form","ds-form"),seed=detail.adopted || c.work;
                let draft=state.forms.get(c.id);
                if(!draft){
                    draft={revision:detail.revision,binding:detail.binding,values:{
                        title:seed.title,authors:(seed.authors || []).join("\n"),year:seed.year || "",venue:seed.venue || "",
                        work_type:({conference:"proceedings-article",journal:"journal-article",preprint:"preprint"}[get(c)?.kind] || seed.work_type),
                        doi:seed.doi || "",paper_form:seed.paper_form || "",
                    }};
                }
                area.append(E("p","ds-note","只更正当前项目采用的书目。原文件、原引用和推荐记录保留。"));
                for(const [key,label] of Object.entries({title:"题名",authors:"作者（每行一位）",year:"发表年份",venue:"期刊或会议全称",
                    work_type:"发表类型",paper_form:"会议形式",doi:"正式 DOI（可留空）"})) {
                    const field=E("label","",label);
                    const input=E(key==="work_type"||key==="paper_form"?"select":key==="authors" || key==="title"?"textarea":"input");
                    if(key==="work_type"){
                        const options={"journal-article":"期刊文章","proceedings-article":"会议论文",preprint:"预印本",unknown:"类型待核对"};
                        if(!options[draft.values[key]])options[draft.values[key]]="其他或待核对";
                        for(const [value,text] of Object.entries(options))input.add(new Option(text,value));
                    }else if(key==="paper_form"){
                        for(const [value,text] of Object.entries({"":"按原始记录核对",unknown:"类型待核对",short:"短文",demo:"Demo",findings:"Findings",workshop:"伴随 Workshop","technical-brief":"技术简报",summary:"摘要"}))input.add(new Option(text,value));
                    }else{
                        input.maxLength=key==="doi"?300:key==="year"?4:key==="authors"?8000:1000;
                        if(key==="year")input.inputMode="numeric";
                        if(key==="title")input.required=true;
                    }
                    input.name=key;input.value=draft.values[key] || "";
                    input.oninput=()=>{draft.values[key]=input.value;state.forms.set(c.id,draft);};
                    field.append(input);form.append(field);
                }
                const submit=button("保存更正",null,"btn ch-card-primary");submit.type="submit";
                form.append(submit,button("重置为当前记录",()=>{state.forms.delete(c.id);showEvidence();},"ch-text-button"));
                form.onsubmit=e=>{
                    e.preventDefault();
                    const raw=draft.values;
                    const correction={...raw,authors:raw.authors.split("\n").map(a=>a.trim()).filter(Boolean),
                        year:raw.year?Number(raw.year):null, paper_form:raw.work_type==="proceedings-article"?raw.paper_form:""};
                    if(raw.year && !/^(1\d{3}|20\d{2}|21\d{2}|2200)$/.test(raw.year)){alert("请填写有效的四位发表年份。",true);return;}
                    decide({action:"correct",correction},draft);
                };
                area.append(form);
            }
            function showEvidence(choices={}) {
                body.replaceChildren();
                const live=get(c), work=detail?.adopted || c.work;
                body.append(E("h3","",work.title),E("p","ds-meta",workLine(work)));
                if(!detail){
                    body.append(E("p","ds-note",historic?"这是原项目的历史推荐，仅显示当时的记录。":live?.status==="ambiguous" ? live.reason : "正在读取本地核对记录…"));
                    if(historic || live?.status==="ambiguous"){origins(body);historyBox(body);}
                    return;
                }
                const result=detail.channel_evaluation, pending=result.status==="pending";
                const statusLine=E("div","ds-status");
                statusLine.append(E("strong","",detail.status_label+" · "+versionOf(c,live)),
                    E("p","",pending?live?.reason || "请核对出处，尚未应用渠道评价。":"评价依据当前采用的书目。"));
                body.append(statusLine);
                const doi=detail.adopted?.doi;
                if(!pending && result.kind==="journal" && /^10\.\d{4,9}\/\S+$/i.test(doi || "")){
                    const links=E("div","ds-journal-links");
                    const path=doi.split("/").map(encodeURIComponent).join("/");
                    addLink(links,"https://doi.org/"+path,"打开期刊论文 · "+doi);
                    addLink(links,"https://api.crossref.org/works/"+path,"到 Crossref 核对 DOI 登记");
                    body.append(links);
                }
                function queryControls(){
                    const query=button(detail.status==="querying"?"正在交叉核验…" : "自动核验外部书目",verify);
                    query.disabled=detail.status==="querying" || state.checks.has(c.id);
                    body.append(query,E("p","ds-note","仅向 Crossref 和 OpenAlex 发送 DOI 或题名。已确认和手动更正的记录会保留。"));
                }
                const preferred=detail.candidates.find(r=>r.candidate_id===live?.proposal) ||
                    detail.candidates.find(r=>r.source_url===c.work.source_url);
                if(pending) {
                    body.append(E("p","",c.work.relation_excerpt));origins(body);
                    sourceDifferences(body);
                    if(writable)queryControls();
                    if(writable && preferred && !preferred.conflicts?.length && detail.status!=="querying" && !state.checks.has(c.id)){
                        body.append(button("确认这条出处",()=>decide({action:"confirm",candidate_id:preferred.candidate_id}),"btn ch-card-primary"),
                            E("p","ds-note","只确认当前项目的书目，不会自动加入文献库。"));
                    }
                }
                if(!pending) {
                    const grades=E("div");body.append(grades);
                    ce.render(grades,result,next=>load(next,true),choices);
                }
                if(writable)correctionForm(body);
                historyBox(body);
                const why=box(body,"为什么值得读 · "+(live?.reading?.scope || c.scope || "仅书目"),pending);
                why.append(E("p","",c.reason || c.explanation),E("p","",c.ranking),E("p","ds-note",c.next_read || c.advice),
                    button("查看可读材料",()=>switchTab("read"),"ch-text-button"));
                if(!pending)origins(why);
                const records=box(body,"身份匹配依据与原始书目",!!detail.errors?.length || pending && detail.candidates.some(r=>r.conflicts?.length));
                records.append(E("p","ds-note",detail.local.title_source),E("p","",detail.local.title));
                if(detail.adopted)record(records,detail.adopted);
                if(detail.local.version==="preprint")records.append(E("p","ds-note","项目原件是预印本，关联正式版后仍保留原件。"));
                const seenRecords=new Set();
                for(const item of detail.candidates) {
                    const key=JSON.stringify([item.provider,item.title,item.doi,item.year,item.venue,item.authors,item.work_type]);
                    if(seenRecords.has(key))continue;
                    seenRecords.add(key);
                    const proposal=box(records,(item.provider || "候选")+" · "+(item.venue || "出处未知")+" · "+(item.year || "年份未知"));
                    record(proposal,item);
                    if(writable && detail.status!=="querying")proposal.append(button("确认关联这条记录",
                        ()=>decide({action:"confirm",candidate_id:item.candidate_id})));
                }
                if(writable)records.append(button("拒绝全部候选",()=>decide({action:"reject"}),"ch-text-button"));
                for(const err of detail.errors || [])body.append(E("p","ch-warning",err));
                if(writable && !pending)queryControls();
            }
            async function decide(payload,base=detail) {
                if(busy || !active())return;
                busy=true;++seq;body.inert=true;
                try {
                    const data=await request(endpoint,{method:"PUT",body:{revision:base.revision,binding:base.binding,...payload}});
                    state.forms.delete(c.id);
                    await sync([c.id]);
                    if(!active())return;
                    detail=data;
                    alert(payload.action==="correct"?"已更正。旧评价可在核对历史中查看。":
                        payload.action==="reject"?"已拒绝，当前评价已清除。":"已确认。当前项目的其他推荐已同步。");
                    showEvidence();source.scrollTop=0;
                    if(get(c)?.paper_id)window.dispatchEvent(new CustomEvent("sra:papers-changed",{detail:{projectId:v.pid,fromDirection:true}}));
                }catch(e){
                    if(active()){
                        alert(textError(e),true);source.scrollTop=0;
                        if(e.status===409){await sync([c.id]);await load();}
                    }
                }finally{busy=false;body.inert=false;}
            }
            async function watch(revision){
                if(state.checks.has(c.id))return state.checks.get(c.id);
                // Watch local status only. Closing a drawer must not strand the
                // list, trigger another provider query or redraw another paper.
                const task=(async()=>{
                    for(let n=0;n<48 && current(v);n++){
                        await new Promise(resolve=>setTimeout(resolve,n?1000:320));
                        if(!current(v))return null;
                        const data=await request(endpoint,{signal:v.reads.signal});
                        if(data.status!=="querying" && data.revision!==revision){
                            await sync([c.id]);return data;
                        }
                    }
                    if(current(v))await sync([c.id]);
                    return null;
                })();
                state.checks.set(c.id,task);
                try{return await task;}finally{state.checks.delete(c.id);}
            }
            async function verify() {
                if(busy || state.checks.has(c.id))return;
                busy=true;
                const rev=detail.revision, token=++seq;
                alert("正在补查书目。可以关闭详情，核验会在后台继续。");source.scrollTop=0;
                body.inert=true;
                try {
                    await request(endpoint+"/query",{method:"POST"});
                    const data=await watch(rev);
                    if(!active() || seq!==token)return;
                    if(!data){
                        alert("暂未收到核验结果，可稍后重新打开这条记录。",true);
                        return;
                    }
                    detail=data;
                    alert(data.status==="matched"?"书目已自动匹配。":data.adopted?"已保留当前采用的记录。":"已完成核验，请查看匹配依据和待核对项。");
                    showEvidence();source.scrollTop=0;
                }catch(e){if(active() && seq===token)alert(textError(e),true);}
                finally{busy=false;body.inert=false;}
            }
            async function load(choices={},keepScroll=false) {
                if(historic || !active() || showing!=="evidence" || get(c)?.status==="ambiguous")return;
                const token=++seq, before=source.scrollTop;
                try {
                    const params=ce.params(choices);
                    let data=await request(endpoint+(params.size?"?"+params:""),{signal:v.reads.signal});
                    if(!active() || seq!==token)return;
                    if(data.status==="querying" || state.checks.has(c.id)) {
                        detail=data;showEvidence(choices);
                        data=await watch(data.revision);
                        if(!active() || seq!==token)return;
                        if(!data){
                            alert("暂未收到核验结果，可稍后重新打开这条记录。",true);return;
                        }
                        choices={};
                    }
                    if(get(c)?.revision!==data.revision || get(c)?.binding!==data.binding)await sync([c.id]);
                    if(!active() || seq!==token)return;
                    detail=data;showEvidence(choices);
                    source.scrollTop=keepScroll?before:0;
                }catch(e){
                    if(active() && seq===token){
                        alert(textError(e),true);
                        if(!detail)body.replaceChildren(button("重新读取",()=>load()));
                    }
                }
            }
            function switchTab(key) {
                showing=key;++seq;body.inert=false;
                tabs.replaceChildren();body.replaceChildren();alert("");
                for(const [key,label] of Object.entries(labels)){
                    const tab=button(label,()=>switchTab(key),"ch-text-button");
                    tab.setAttribute("aria-pressed",String(key===showing));tabs.append(tab);
                }
                source.scrollTop=0;
                if(showing==="read")showRead();
                else if(showing==="people")showPeople();
                else {showEvidence();load();}
            }
            switchTab(mode);
        }
        redraw();
        if(!historic && !state.loading && (!state.data || state.stage!==official?.status)){
            state.loading=true;state.stage=official?.status;refresh();
        }
        return host;
    }
    return {mount};
})();
