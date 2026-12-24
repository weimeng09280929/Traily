/* Main-app conversation controller. Server messages/materials are authoritative.
   localStorage holds drafts, the last opened direction, unconfirmed requests and settings
   for NOT YET created conversations. No model retries run from reads or timers. */
(() => {
    "use strict";
    const BASE=window.SRA_API_BASE || "", $=id=>document.getElementById(id);
    const g={app:null,v:null,projects:[],projectsLoaded:false,cap:null,capPromise:null,listTicket:0,sideTicket:0,recentTicket:0,recent:[],recentLoaded:false,recentNext:null,projectNext:null,projectExpanded:false,files:new Map(),folders:new Map(),expandedFolders:new Set()};
    const uid=()=>crypto.randomUUID();
    const E=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!=null)n.textContent=text;return n;};
    const button=(text,fn,cls="btn btn-secondary")=>{const b=E("button",cls,text);b.type="button";b.onclick=fn;return b;};
    function iconButton(text,fn,cls,kind){const b=button('',fn,cls),icon=E('span','sra-nav-icon sra-nav-'+kind);icon.setAttribute('aria-hidden','true');b.append(icon,E('span','ch-nav-name',text));return b;}
    const store={get(key,fallback=null){try{return JSON.parse(localStorage.getItem(key)) ?? fallback;}catch(_){return fallback;}},set(key,value){try{localStorage.setItem(key,JSON.stringify(value));}catch(_){}},remove(key){try{localStorage.removeItem(key);}catch(_){}}};
    const scope=(pid,cid)=>`${pid || "new"}/${cid || "draft"}`;
    const draftKey=v=>"sra.ch.draft."+scope(v.pid,v.cid), pendingKey=v=>"sra.ch.pending."+scope(v.pid,v.cid);
    const discussionDraftKey=v=>"sra.ch.discussion-draft."+scope(v.pid,v.cid);
    const directionKey=v=>"sra.ch.direction."+scope(v.pid,v.cid);
    const directionSourceKey=v=>"sra.ch.direction-source."+scope(v.pid,v.cid);
    const directionFollow=/(继续|展开|细讲|深入|详细)[^。！？!?\n]{0,38}(方向|选题)|(方向|选题)[^。！？!?\n]{0,18}(继续|展开|怎么开始|第一步)/;
    const current=v=>!!v && g.v===v && v.root.isConnected;
    const path=(v,suffix="")=>`/api/projects/${encodeURIComponent(v.pid)}/conversations/${encodeURIComponent(v.cid)}${suffix}`;
    const textError=e=>e.status===404 ? (String(e.message).includes("数据库") ? "项目数据不可用：数据库缺失。未创建替代项目或空库。" : String(e.message).includes("对话") ? "会话不存在或不属于当前项目，请重新选择。" : "项目或请求不存在，请核对归属；不会自动新建替代项目。") : e.message;
    async function request(url,{method="GET",body,signal,timeout=30000}={}) {
        const controller=new AbortController(), timer=setTimeout(()=>controller.abort(),timeout);
        const stop=()=>controller.abort();signal?.addEventListener("abort",stop,{once:true});
        if(signal?.aborted)controller.abort();
        try {
            // 模型偏好随每个请求走请求头：对话页和设置抽屉共享 localStorage 里的
            // 同一个选择，服务端据此在本次请求内覆盖 tasks.yaml 的默认路由。
            // 只对会真的调用模型的写请求带（POST/PATCH），GET 读列表不需要，
            // 带上反而会让缓存键多出一个维度。
            const headers=body===undefined ? {} : {"Content-Type":"application/json"};
            if(method!=="GET" && method!=="HEAD"){
                const preferred=localStorage.getItem(MODEL_KEY);
                if(preferred)headers["X-SRA-Model"]=preferred;
            }
            const r=await fetch(BASE+url,{method,signal:controller.signal,headers,body:body===undefined ? undefined : JSON.stringify(body)});
            const data=await r.json().catch(()=>({}));
            if(!r.ok)throw Object.assign(new Error(typeof data.detail==="string" ? data.detail : data.detail?.message || `请求失败（${r.status}）`),{status:r.status,data});
            return data;
        } finally {clearTimeout(timer);signal?.removeEventListener("abort",stop);}
    }
    async function capabilities() {
        if(g.cap)return g.cap;
        if(!g.capPromise)g.capPromise=(async()=>{
            try {
                const c=await request("/api/conversation-capabilities");
                if(c.version!==1 || !c.project_conversations || !c.durable_start || !c.message_tail)throw new Error("后端会话能力版本不匹配，请更新后端后重试。");
                $('ch-conversation-search').disabled=!c.conversation_search;$('ch-conversation-search').title=c.conversation_search?'搜索已保存的对话标题和项目':'当前后端尚未加载对话搜索';return g.cap=c;
            }catch(e){
                if(e.status===404){
                    // A project/conversation 404 NEVER takes this path. Confirm
                    // route absence from the running backend's own API schema.
                    try {
                        const schema=await request("/openapi.json");
                        if(schema.paths && !schema.paths["/api/conversation-capabilities"])
                            throw Object.assign(new Error("当前后端尚未加载多会话接口。请更新或重启后端后再使用；不会退回旧项目级聊天。"),{missingCapability:true});
                    }catch(check){if(check.missingCapability)throw check;}
                    throw new Error("暂时无法核对后端会话能力，请检查服务或代理连接；尚不能判断需要重启。");
                }
                throw e;
            }
        })().finally(()=>{g.capPromise=null;});
        return g.capPromise;
    }
    function fail(v,e){if(!current(v))return;v.error=textError(e);v.r.error.hidden=false;v.r.error.textContent=v.error;
        const moved=e.data?.detail;if(moved?.code==='conversation_moved'){
            v.writable=false;v.remoteBusy=false;clearTimeout(v.timer);clearTimeout(v.taskTimer);
            v.r.error.append(E('p','','未发送内容仍保留在旧归属，不会自动带入或发送到新项目。'),button('打开新的所属项目',()=>{
                if(hasUnsent(v.pid,v.cid)&&!confirm('旧归属中的文字、请求编号和文件选择仍保留，不会自动带到新项目。可以先复制文字、处理附件；是否仅打开新的归属？'))return;
                g.app.navigate({projectId:moved.project_id,conversationId:moved.conversation_id,page:'dashboard'});
            }),button('复制保留的文字',async()=>{const text=v.r.input.value||v.pending?.body?.content||'';try{await navigator.clipboard.writeText(text);}catch(_){v.r.input.focus();v.r.input.select();}},'ch-text-button'));
        }
    }
    function notice(v,text){if(!current(v))return;v.r.error.hidden=!text;v.r.error.textContent=text;}
    function saveDraft(v){store.set(draftKey(v),{text:v.r.input.value,settings:readSettings(v),domain:v.r.domain.value,domainConfirmed:v.domainConfirmed===true,selectedItemId:v.selectedItemId || null,paperIds:v.paperIds.slice(),planRequest:v.planRequest || null,planMethod:v.r.planMethod?.value || ""});}
    function compactName(text,fallback){
        const topic=text.match(/(?:联邦学习|大模型|机器学习|深度学习|隐私计算|对抗攻击|漏洞挖掘|程序分析|软件测试|检索增强|图神经网络|编译器|分布式系统|联邦学习)[^，,。！？\n；;]{0,12}/)?.[0];
        const cleaned=(topic || text.replace(/^.*?(?:感兴趣的方向是|研究主题是|研究方向是)[：:]?/,'')) .replace(/\s+/g," ").replace(/^(这是我第一次做研究[，,]?|我目前的研究问题是[：:]?|我想(?:研究|了解|做)|请(?:你|帮我)?(?:检索|搜索|分析|讨论|研究)?|帮我(?:检索|查找|分析))\s*/g,"").split(/[。！？\n]/)[0].split(/[，,；;]|(?:并且|并整理|并分析|想请你|请帮我)/)[0].trim();
        if(/第一次|没(?:有)?(?:方向|经验)|带我|新手|你好|不确定/.test(cleaned))return fallback;
        return cleaned.length>=3 && [...cleaned].length<=24 ? cleaned : fallback+" · "+new Date().toLocaleDateString("zh-CN",{month:"numeric",day:"numeric"});
    }
    function discussionName(text,stage){text=text.replace(/(?:不|不要)(?:直接|自动)?生成方案/g,'');return /方案|可行/.test(text)?'方案设计与审阅':/问题|选题/.test(text)?'细化研究问题':/文献|论文|现状/.test(text)?'梳理文献与现状':({orientation:'明确兴趣与条件',literature:'了解研究现状',question:'讨论研究问题',design:'方案设计与审阅'})[stage] || '研究讨论';}
    function navigationContext(){
        const route=g.app.getRoute(),name=projectName(route.projectId),label=$("ch-current-project");
        label.replaceChildren();if(route.projectId){const icon=E('span','sra-nav-icon sra-nav-folder');icon.setAttribute('aria-hidden','true');label.append(icon);}label.append(E('span','ch-nav-name',route.projectId ? name : "首次发送后建立项目"));label.title=route.projectId ? name : "尚未选择项目，不会自动创建";label.disabled=!route.projectId;
        if(route.projectId&&route.page==='project-overview')label.setAttribute('aria-current','page');else label.removeAttribute('aria-current');
        $('ch-project-new').disabled=!route.projectId;
        $('ch-project-new').hidden=!route.projectId;
        $('ch-project-new').textContent='在本项目新建对话';
        document.querySelectorAll('.ch-current-materials .nav-item').forEach(n=>{n.setAttribute('aria-disabled',String(!route.projectId));n.hidden=!route.projectId;n.tabIndex=route.projectId?0:-1;});
        document.querySelector('.ch-current-materials .nav-more').hidden=!route.projectId;
        const top=$("current-project-id");top.textContent=route.projectId ? name : "未选择";top.title=route.projectId ? name : "尚未建立研究项目";
    }
    const popupSelector='.ch-row-menu,.ch-title-menu,.ch-settings,.ch-plan-tools,.ch-stage-nav';
    function closePopups(except=null,{focus=false}={}){
        document.querySelectorAll(popupSelector).forEach(n=>{if(n.open && n!==except){const hadFocus=n.contains(document.activeElement);n.open=false;if(focus&&hadFocus){if(n===g.v?.r.planTools)closePlanTools(g.v);else n.querySelector('summary')?.focus({preventScroll:true});}}});
        const v=g.v;if(v && !v.r.downloadPanel.hidden && except!==v.r.downloadPanel){v.r.downloadPanel.hidden=true;v.r.downloadToggle.setAttribute('aria-expanded','false');if(focus)v.r.downloadToggle.focus({preventScroll:true});}
    }
    function rowMenu(label,fn,details='',move=null,remove=null){const d=E('details','ch-row-menu'),s=E('summary','','⋯'),popup=E('div','ch-row-popup');s.setAttribute('aria-label',label);popup.append(E('small','',label.replace(/^(项目|对话)操作：/,'')));if(details)popup.append(E('small','',details));popup.append(button('重命名',()=>{d.open=false;s.focus({preventScroll:true});fn();},'ch-side-rename'));if(move&&g.cap?.conversation_moves)popup.append(button('移动到项目',()=>{d.open=false;move();},'ch-side-rename'));if(remove)popup.insertBefore(button('删除项目',()=>{d.open=false;remove();},'ch-side-delete'),popup.children[1]||null);d.append(s,popup);return d;}
    function hasUnsent(pid,cid){const key=scope(pid,cid),draft=store.get('sra.ch.draft.'+key,{}),v=g.v;
        return !!(draft.text?.trim()||draft.planRequest||draft.selectedItemId||draft.paperIds?.length||store.get('sra.ch.file.'+key)||g.files.has(key)||store.get('sra.ch.pending.'+key)||store.get('sra.ch.task-pending.'+key)||(v?.pid===pid&&v.cid===cid&&v.r.input.value.trim()));
    }
    async function openMove(pid,cid,title){
        g.closeMove?.();closePopups();
        const dialog=E('dialog','case-dialog ch-move-dialog'),body=E('div'),status=E('p','ch-warning'),select=E('select');
        select.setAttribute('aria-label','移动目标项目');select.add(new Option('请选择目标项目',''));
        const key='sra.ch.move.'+scope(pid,cid),prefix=`/api/projects/${encodeURIComponent(pid)}/conversations/${encodeURIComponent(cid)}`;
        let pending=store.get(key),passed=null,cursor=0,checking=false,submitting=false,closed=false,serial=0,read=null;
        const wire=p=>({request_id:p.request_id,target_project_id:p.target_project_id,expected_token:p.expected_token,acknowledge_history:true});
        const same=(a,b)=>!!a&&!!b&&a.request_id===b.request_id&&a.target_project_id===b.target_project_id&&a.expected_token===b.expected_token;
        const refused=(r,p)=>r?.move_state==='not_executed'&&same(r,p)&&r.conversation_id===cid;
        if(pending)pending={...pending,client_state:refused(pending.result,pending)?'not_executed':pending.client_state==='completed'?'completed':'unknown'};
        const live=()=>!closed&&dialog.isConnected&&g.closeMove===close;
        function close(){closed=true;serial++;read?.abort();dialog.close();dialog.remove();if(g.closeMove===close)g.closeMove=null;}
        g.closeMove=close;
        function invalidate(){serial++;read?.abort();read=null;checking=false;passed=null;}
        function render(){
            select.disabled=!!pending;
            submit.disabled=submitting||checking||!passed||passed.serial!==serial||passed.target!==select.value||!passed.token||!!pending&&pending.client_state!=='not_executed';
            check.disabled=submitting||checking||!pending&&!select.value;
            check.textContent=pending&&pending.client_state!=='not_executed'?'核对原移动结果':'预检查所选项目';
            reset.hidden=!pending||!refused(pending.result,pending)||pending.client_state!=='not_executed';reset.disabled=submitting||checking;
            cancel.textContent=submitting?'关闭窗口':'取消';
        }
        function persist(next,op){
            const latest=store.get(key);if(!same(latest,op))return false;
            store.set(key,next);pending=next;return true;
        }
        function finish(result,op){
            if(!live())return;
            if(same(store.get(key),op))store.remove(key);
            g.folders.delete(pid);g.folders.delete(result.project_id);window.dispatchEvent(new CustomEvent('sra:projects-changed'));
            close();g.app.navigate({projectId:result.project_id,conversationId:cid,page:'dashboard'});
        }
        function accept(result,op){
            if(result?.move_state==='completed'&&result.request_id===op.request_id&&result.conversation_id===cid){
                const saved=persist({...op,client_state:'completed',result},op);if(saved)finish(result,op);return saved;
            }
            if(refused(result,op)){
                const saved=persist({...op,client_state:'not_executed',result},op);
                if(saved&&live()){invalidate();status.textContent=result.message+'；本次提交已明确拒绝且未执行。可以重新选择目标；保留同一目标时，请重新预检查。';render();}
                return saved;
            }
            return false;
        }
        const cancel=button('取消',close),reset=button('重新选择目标',()=>{
            const latest=store.get(key);
            if(!same(latest,pending)||!refused(latest?.result,latest)||latest.client_state!=='not_executed'){
                pending=latest||pending;status.textContent='原移动结果尚未确定，请先核对原请求，不能重新选择目标。';render();return;
            }
            // Only an exact, server-fenced refusal authorizes discarding this
            // operation. A 404 or an arbitrary 409 is never this proof.
            store.remove(key);pending=null;invalidate();select.value='';status.textContent='请选择目标项目，再重新预检查和明确确认。';render();select.focus();
        });reset.hidden=true;
        const submit=button('确认移动',async()=>{
            if(submitting||checking||!passed||passed.serial!==serial||passed.target!==select.value||!passed.token||pending&&pending.client_state!=='not_executed')return;
            if(hasUnsent(pid,cid)){status.textContent='存在未发送草稿、附件选择或未确认请求，请先回原对话处理；不会自动发送或转移这些内容。';return;}
            const latest=store.get(key);
            if(latest&&!same(latest,pending)){pending=latest;invalidate();status.textContent='另一窗口已有移动记录，请先核对原结果。';render();return;}
            const op={request_id:pending?.request_id||'move-'+uid(),target_project_id:passed.target,expected_token:passed.token,acknowledge_history:true};
            pending={...op,client_state:'unknown'};store.set(key,pending);submitting=true;passed=null;status.textContent='正在提交移动；关闭窗口不会撤销已经提交的操作。';render();
            try{const result=await request(prefix+'/move',{method:'POST',body:wire(op)});if(!accept(result,op)&&live())status.textContent='移动结果尚未确认，请核对原移动结果。';}
            catch(e){
                if(accept(e.data?.detail,op))return;
                if(live()){
                    status.textContent=e.data?.detail?.code==='conversation_moved'?'对话归属已变化，这不等于本次未执行。请核对原请求和现有归属。':'移动结果尚未确认，请核对原移动结果；已保留原编号和目标，不会自动重发或重新选择。';
                    const moved=e.data?.detail;
                    if(moved?.code==='conversation_moved')status.append(button('查看现有归属',()=>{if(live()){close();g.app.navigate({projectId:moved.project_id,conversationId:moved.conversation_id,page:'dashboard'});}}));
                }
            }finally{submitting=false;if(live())render();}
        });
        const check=button('预检查所选项目',async()=>{
            if(submitting||checking||!pending&&!select.value)return;
            // Read current persistent state, including a response which arrived
            // after an earlier dialog closed. Never mutate another window.
            const latest=store.get(key);if(latest)pending={...latest,client_state:refused(latest.result,latest)?'not_executed':latest.client_state==='completed'?'completed':'unknown'};
            const target=select.value,op=pending?wire(pending):null,ticket=++serial;
            checking=true;passed=null;read=new AbortController();const controller=read;status.textContent=pending&&pending.client_state!=='not_executed'?'正在核对原移动结果…':'正在核对真实关联和执行状态…';render();
            try{
                if(pending&&pending.client_state!=='not_executed'){
                    const result=await request(prefix+'/move-requests/'+encodeURIComponent(op.request_id),{signal:controller.signal});
                    if(!live()||ticket!==serial)return;
                    if(!accept(result,op))status.textContent='尚无与本次提交完全对应的最终回执；原提交仍可能执行，请保留编号和目标继续核对。';
                    return;
                }
                const result=await request(prefix+'/move-precheck?target_project_id='+encodeURIComponent(target),{signal:controller.signal});
                if(!live()||ticket!==serial||select.value!==target)return;
                if(result.target_project_id!==target)throw new Error('预检查的目标不匹配，请重新选择并核对。');
                passed=result.can_move?{target,token:result.token,serial:ticket}:null;
                status.textContent=result.can_move?'预检查通过。请核对目标项目与历史来源说明，然后明确确认。':result.reasons.map(r=>r.message).join('；');
            }catch(e){
                if(!live()||ticket!==serial||e.name==='AbortError')return;
                status.textContent=op&&pending?.client_state!=='not_executed'?'尚无可确认的最终回执；原提交仍可能执行，不能清除编号或重新选择目标。':e.message;
            }finally{if(live()&&ticket===serial){checking=false;read=null;render();}}
        });
        const load=button('加载更多目标项目',async()=>{
            try{const data=await request('/api/projects?limit=20&offset='+cursor);if(!live())return;
                for(const p of data.projects)if(p.project_id!==pid){const label=(p.display_name||p.topic)+' · '+timeLabel(p.created_at)+' · '+p.project_id.slice(-8),option=[...select.options].find(o=>o.value===p.project_id);if(option)option.text=label;else select.add(new Option(label,p.project_id));}
                cursor=data.next_offset;load.hidden=cursor===null;
                if(select.options.length===1&&cursor===null&&!pending)status.textContent='没有其他已有项目可供选择；这里不会自动创建目标项目。';
            }catch(e){if(live()){status.textContent='目标项目暂时无法读取：'+e.message;load.textContent='重试读取目标项目';}}
        });
        if(pending){select.add(new Option('上次移动目标 · '+pending.target_project_id.slice(-8),pending.target_project_id));select.value=pending.target_project_id;}
        select.onchange=()=>{invalidate();status.textContent='目标已改变，请重新进行服务端预检查。';render();};
        dialog.append(E('h2','','移动到项目'),E('p','',`对话：${title}；当前项目：${projectName(pid)}。仅支持无关联材料的普通文字对话。`),E('p','','历史消息会保留。移动后，新的讨论使用目标项目的资料；原项目已确认的研究条件和成果不会因此成为目标项目的正式记录。'),body,status);
        if(hasUnsent(pid,cid)){body.append(E('p','','请先处理未发送文字、待上传文件、准备中的材料关联或未确认请求。原草稿保留，不会自动发送。'),button('返回原对话处理草稿',()=>{close();g.app.navigate({projectId:pid,conversationId:cid,page:'dashboard'});}),cancel);}
        else{
            body.append(E('label','','目标项目'),select,load,check,submit,reset,cancel);
            status.textContent=pending?.client_state==='not_executed'?pending.result.message+'；本次提交已明确拒绝且未执行，可以重新选择目标或重新预检查。':pending?'保留了原移动请求编号和目标。请核对原移动结果；没有回执不等于未执行。':'请选择目标项目，预检查后再明确确认。';
        }
        dialog.addEventListener('cancel',e=>{e.preventDefault();close();});document.body.append(dialog);dialog.showModal();render();load.click();cancel.focus();
    }
    function readSettings(v){return {guidance_mode:v.r.mode.value,entry_stage:v.r.stage.value,discussion_goal:v.r.goal.value,...(v.discussionStep ? {discussion_step:v.discussionStep} : {})};}
    function setSettings(v,s){v.r.mode.value=s.guidance_mode || "direct";v.r.stage.value=s.entry_stage || "orientation";v.r.goal.value=s.discussion_goal || "";v.discussionStep=s.discussion_step || null;}

    const discussionLabels={conditions:'兴趣与条件',exploration:'选题探索',reading:'论文与资料',synthesis:'研究现状与缺口',question:'研究问题',design:'研究方法'};
    const entrySteps={orientation:'conditions',literature:'reading',question:'question',design:'design'};
    const discussionId=v=>v.pendingDiscussion?.step || v.discussionStep || (v.meta ? entrySteps[v.meta.entry_stage] : v.researchRoute?.discussion_step) || entrySteps[v.r.stage.value];
    function settleDiscussionDraft(v,choice){
        if(!choice || v.pendingDiscussion!==choice || v.meta?.discussion_step!==choice.step)return;
        v.pendingDiscussion=null;
        const key=discussionDraftKey(v);
        if(store.get(key)?.id===choice.id)store.remove(key);
    }
    function paintResearchRoute(v){
        if(!current(v))return;
        const box=v.r.researchRoute;box.hidden=!v.cid || !v.researchRoute || !!v.material?.teaching;
        if(box.hidden)return;
        const route=v.researchRoute,selected=route.steps.find(s=>s.id===discussionId(v));
        const signature=JSON.stringify([route,selected?.id,v.busy,v.remoteBusy]);if(v.routeSignature===signature)return;v.routeSignature=signature;
        const open=box.querySelector('details')?.open || false,focused=box.contains(document.activeElement);box.replaceChildren();
        const details=E('details','ch-route-details');details.open=open;
        details.append(E('summary','','选择讨论起点'));
        const choices=E('div','ch-route-choices');choices.setAttribute('aria-label','选择本次科研讨论步骤');
        for(const s of route.steps){const b=button(discussionLabels[s.id],()=>chooseResearchStep(v,s.id),'ch-text-button');b.dataset.researchStep=s.id;b.setAttribute('aria-pressed',String(s===selected));b.disabled=v.busy||v.remoteBusy;b.append(E('small','ch-option-expectation',s.id==='design'?'先讨论怎样回答问题、如何比较和需要哪些条件。':s.id==='reading'?'讨论已有资料，或弄清需要补充哪些证据。':s.purpose));choices.append(b);}
        details.append(E('p','muted small','选择只调整讨论起点，下次发送时使用。正式材料状态保持原样。'),choices);
        if(selected?.action==='discuss' && selected.content && !selected.blocked_reason){
            details.append(button('将讨论提纲填入输入框',()=>preparePlanInput(v,selected.content,null),'ch-text-button'));
        }
        box.append(details);
        if(focused)(details.querySelector('[aria-pressed="true"]:not(:disabled)') || details.querySelector('summary')).focus({preventScroll:true});
    }
    function chooseResearchStep(v,id){
        if(!current(v)||!v.cid||v.busy||v.remoteBusy||!Object.hasOwn(discussionLabels,id))return;
        v.pendingDiscussion={step:id,id:uid()};
        store.set(discussionDraftKey(v),v.pendingDiscussion);
        paintHeader(v);
        notice(v,'已选讨论起点。下次发送时使用，正式材料状态保持原样。');
    }
    async function loadResearchRoute(v){
        if(!v.cid||!g.cap?.research_discussion_route||v.material?.teaching)return;
        const ticket=v.routeRead=(v.routeRead||0)+1;
        const route=await request(path(v,'/research-route'),{signal:v.reads.signal});
        if(!current(v)||ticket!==v.routeRead)return;v.researchRoute=route;paintHeader(v);
    }
    function projectName(pid){const p=g.projects.find(x=>x.project_id===pid) || (g.currentProject?.project_id===pid ? g.currentProject : null), shared=g.v?.pid===pid ? g.v.material?.project : null;return p?.display_name || shared?.display_name || p?.topic || shared?.topic || pid || "开始新研究";}
    function paintHeader(v){
        if(!current(v))return;
        v.r.onboarding.hidden=!!v.cid || !!v.messages.length || !['conditions','exploration'].includes(discussionId(v)) || !!v.material?.teaching;
        v.root.classList.toggle('has-project',!!v.pid);
        v.root.classList.toggle('is-new-research',!v.pid && !v.messages.length);
        v.r.project.textContent=projectName(v.pid);v.r.project.title=projectName(v.pid);v.r.title.textContent=v.meta?.title || (v.pid ? "项目工作区" : "新对话");v.r.title.title=v.r.title.textContent;
        const flow=v.material?.workflow;
        const branch=flow?.flow, boundary=v.material?.product_boundary || flow?.product_boundary;
        v.r.progress.textContent='正在讨论：'+(v.meta?.discussion_goal && !v.discussionStep && !v.pendingDiscussion ? v.meta.discussion_goal : discussionLabels[discussionId(v)] || '兴趣与条件')+(v.pendingDiscussion?'（未保存）':'');
        const questionState=branch?.question ? branch.steps?.find(s=>s.kind==='question')?.state==='问题待复核' ? '研究问题待复核' : '研究问题已确认' : branch?.questions?.length ? '已有正式问题，尚未选定当前问题' : '研究问题尚未确认';
        const planState=branch?.planReady ? '方案已采纳' : branch?.plan ? '方案待复核' : branch?.plans?.length ? '已有正式方案，尚未选定当前版本' : '当前方案尚未采纳';
        v.r.formalProgress.textContent='正式材料：'+(branch ? [questionState,planState].join(' · ') : v.pid ? '待核对' : '尚未确认研究问题或采纳方案');
        v.r.renameProject.hidden=!v.pid;v.r.deleteProject.hidden=!v.pid;v.r.rename.hidden=!v.cid;
        if(v.r.move)v.r.move.hidden=!v.cid||!g.cap?.conversation_moves||!!v.material?.teaching;
        if(v.r.moveHistory){v.r.moveHistory.hidden=!v.meta?.movement_history?.length;v.r.moveHistory.textContent=v.meta?.movement_history?.map(m=>'此对话于 '+timeLabel(m.created_at)+' 从「'+m.source_name+'」移动到「'+m.target_name+'」。历史消息保留原语境，新的讨论使用当前项目资料。').join('\n')||'';}
        v.r.identity.hidden=!v.pid;
        v.r.panelToggle.hidden=!v.pid;v.r.downloadToggle.hidden=!v.pid;
        v.r.project.onclick=()=>{if(v.pid)g.app.navigate({projectId:v.pid,page:'project-overview'});};
        v.r.fullName.textContent='项目：'+projectName(v.pid)+'；对话：'+v.r.title.textContent;
        v.r.downloadToggle.disabled=!v.pid;
        v.r.downloadToggle.classList.toggle('ch-muted-download',!v.material?.workspace?.items?.length && !v.material?.workflow?.materials?.length);
        v.r.summary.hidden=!v.pid || !!v.cid;
        const contextHint=boundary?.restricted ? "该历史项目的后续执行受限，已有材料仍可查看、导出；本轮只讨论问题与研究方案。" : branch?.next?.action==="revise" || boundary?.reason==="review_required" ? "问题、方案或来源需要复核，先核对变化，不直接认定方案就绪。" : branch?.planReady ? "方案已可审阅；可以讨论修改或导出，不代表结论得到验证。" : !v.material?.papers?.length ? "尚无可用论文材料，先讨论兴趣或需补充的证据；尚未完成文献检索。" : flow?.continuation?.hint || "可以结合本项目已有材料继续讨论。";
        if(v.pid && !v.cid){v.r.welcome.hidden=true;v.r.summaryText.textContent=branch?.question ? (branch.question.needs_review?'待复核问题：':'已确认问题：')+branch.question.title : '选择一段已有对话继续，或在下方开始新讨论。首次发送才保存新会话。';}
        v.r.continueHint.hidden=!v.cid || !v.messages.length;
        v.r.continueHint.textContent=contextHint;
        v.r.summaryHint.textContent=[contextHint,...(branch?.issues || [])].join(' ');v.r.confirmedQuestion.textContent=branch ? questionState : '正式问题状态待核对。';v.r.confirmedQuestion.hidden=!!branch?.question;
        v.r.confirmedBrief.textContent=Object.entries(v.material?.workspace?.brief || {}).filter(([k,val])=>typeof val==='string'&&val.trim()).map(([k,val])=>(({goal:'研究目标',background:'已有基础',resources:'资源条件',time_budget:'时间安排',constraints:'约束'})[k] || k)+ '：'+val).join('；') || '尚无已保存的研究条件';
        v.r.confirmedBrief.hidden=!Object.values(v.material?.workspace?.brief || {}).some(val=>typeof val==='string'&&val.trim());
        if(v.r.backgroundScope)v.r.backgroundScope.hidden=!v.pid;
        v.r.researchSummary.hidden=!v.pid || !!v.materialTab&&v.materialTab!=='overview';v.r.composeScope.textContent=v.pid ? '归属：'+projectName(v.pid) : '独立新研究';v.r.composeScope.title=v.r.composeScope.textContent;
        navigationContext();
        v.r.belongsLabel.textContent=v.cid ? "当前对话所属项目" : "新对话所属项目（发送前选择）";
        v.r.belongs.disabled=!!v.cid||v.busy||v.startPending||!!v.pending;
        v.r.belongsNote.textContent=v.cid ? (g.cap?.conversation_moves?'整理放错项目的普通文字对话，可使用对话操作中的“移动到项目”；关联材料的对话须先通过预检查。':'这段对话属于当前项目；可从项目文件夹开启另一段讨论。') : '选择后打开该项目的新对话草稿；当前输入和附件独立保留，返回可继续。明确发送后才保存新会话。';
        const chosen=v.pid || "";
        v.r.belongs.replaceChildren(new Option("＋ 开始新研究",""));
        for(const p of g.projects)v.r.belongs.add(new Option(p.display_name || p.topic || p.project_id,p.project_id));
        v.r.belongs.add(new Option("选择其他已有项目…","__more__"));
        if(chosen && !g.projects.some(p=>p.project_id===chosen))v.r.belongs.add(new Option(projectName(chosen),chosen));
        v.r.belongs.value=chosen;
        v.r.domainWrap.hidden=!!v.pid;
        v.r.import.disabled=!v.writable || v.busy;
        v.r.send.disabled=!v.writable || v.busy || v.remoteBusy || v.deliveryBusy || v.settingsSaving;
        v.r.saveSettings.disabled=!!(v.material?.teaching || v.settingsSaving || v.busy || v.cid && !v.meta);
        // 发送按钮现在是圆形图标，不能再往 textContent 里写「提交中…」——
        // 那会把箭头图标整个替换成文字、把圆钮撑成方块。状态走 data-state，
        // 由 CSS 切换图标/转圈，可读文案交给 aria-label 和 title。
        const sendState=v.busy ? "busy" : v.remoteBusy ? "remote" : v.pending?.awaiting_upload ? "upload" : v.startPending ? "confirm" : "idle";
        v.r.send.dataset.state=sendState;
        const sendLabel={busy:"提交中…",remote:"当前会话处理中",upload:"继续上传并发送",confirm:"核对并继续首次发送",idle:"发送"}[sendState];
        v.r.send.setAttribute("aria-label",sendLabel);
        v.r.send.title=sendLabel;
        v.r.pendingPlan.hidden=!v.planRequest;
        paintFile(v);
        paintResearchRoute(v);
        v.r.entryStageLabel.hidden=!v.r.researchRoute.hidden;
        paintResearchRoute(v);
        const ref=v.material?.teaching_reference;
        v.r.handoff.hidden=!ref || v.messages.some(m=>!m.optimistic);
        if(ref&&!v.r.handoff.hidden){
            const conditions=v.material.workspace.brief;
            v.r.handoff.replaceChildren(E('h3','','已从案例带入参考资料'),E('p','',`公开资料：${ref.source_titles?.join('；') || '见文献与资料中的来源清单'}。`),E('p','',`你明确提供的条件：${[conditions.resources,conditions.time_budget].filter(Boolean).join('；') || '尚未提供，待你确认'}。教学条件不会作为你的事实。`),E('p','','参考问题与方案仍是教学参考；本项目尚未确认正式问题或方案。可以先核对自己的条件，或结合资料讨论候选问题。'),button('查看带入的资料',()=>openMaterial(v,'papers')),button('先核对我的条件',()=>{if(!v.r.input.value.trim()){v.r.input.value='请先和我核对自己的研究条件；没有提供的信息保持待确认，不采用教学设定。';saveDraft(v);}v.r.input.focus();}));
        }
        window.SRA_TEACHING?.decorate(v);
    }
    async function catalogCapability(){
        const cap=await capabilities();
        if(!cap.catalog_navigation || !cap.project_exports)throw new Error("当前后端尚未加载项目导航与产物目录接口，请更新／重启后端。当前主服务不会被页面自动重启。");
    }
    const timeLabel=value=>value ? new Date(value).toLocaleString("zh-CN",{month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit"}) : "时间未记录";
    async function projects({append=false}={}){
        const ticket=++g.listTicket;
        if(!g.projectsLoaded)$("ch-projects").replaceChildren(E("p","ch-side-caption","正在读取项目…"));
        const pid=g.app.getRoute().projectId, offset=append ? g.projectNext : 0;
        if(append && offset===null)return;
        try {await catalogCapability();const data=await request(`/api/projects?limit=${!append && g.projectExpanded ? 10 : 5}&offset=${offset || 0}&q=${encodeURIComponent($("ch-project-search").value.trim())}&include_project_id=${encodeURIComponent(pid || "")}`);
            if(ticket!==g.listTicket)return;
            g.projectsLoaded=true;g.projectNext=data.next_offset;g.currentProject=data.current_project;
            const rows=append ? [...g.projects,...data.projects] : data.projects;
            g.projects=[...new Map(rows.map(p=>[p.project_id,p])).values()];
            paintProjects();navigationContext();if(g.v)paintHeader(g.v);
        }catch(e){if(ticket===g.listTicket)$("ch-projects").replaceChildren(E("p","ch-side-error",e.message),button("重试读取",()=>projects(),"ch-side-link"));}
    }
    function paintProjects(){
        const target=$("ch-projects");if(!target)return;
        if(!g.projectsLoaded){target.replaceChildren(E("p","ch-side-caption","正在读取项目…"));return;}
        const focusedToggle=document.activeElement?.matches('.ch-folder-toggle')?document.activeElement.closest('.ch-folder')?.dataset.projectId:null;
        const q=$("ch-project-search").value.trim(), pid=g.app.getRoute().projectId;
        target.replaceChildren();
        let rows=g.projects.slice(0,g.projectExpanded ? g.projects.length : 5);
        if(!q && g.currentProject?.project_id===pid && !rows.some(p=>p.project_id===pid))rows=[...(g.projectExpanded?rows:rows.slice(0,4)),g.currentProject];
        for(const p of rows){
            const name=p.display_name || p.topic || p.project_id;
            const b=iconButton(name,()=>g.app.navigate({projectId:p.project_id,conversationId:g.app.getRoute().projectId===p.project_id?g.app.getRoute().conversationId:null,page:"project-overview"}),"ch-project-link",'folder');
            b.id='ch-project-link-'+p.project_id;
            b.title=`${p.display_name || p.topic} · 最近活动 ${timeLabel(p.activity_at)}`;b.dataset.projectId=p.project_id;b.classList.toggle("selected",p.project_id===pid);b.setAttribute("aria-current",p.project_id===pid ? "true" : "false");
            const sameName=rows.filter(x=>(x.display_name||x.topic)===(p.display_name||p.topic)).length>1;
            if(sameName)b.append(E('small','ch-project-disambiguator',timeLabel(p.created_at || p.activity_at)+' · '+p.project_id.slice(-6)));
            if(p.data_status!=='available')b.append(E('small','ch-project-disambiguator','资料暂不可用'));
            if(p.project_id===pid)b.append(E('small','ch-folder-current','当前项目'));
            const row=E('div','ch-project-row ch-folder');row.dataset.projectId=p.project_id;
            const expanded=g.expandedFolders.has(p.project_id),toggle=button(expanded?'▾':'▸',()=>toggleFolder(p.project_id),'ch-folder-toggle');
            toggle.setAttribute('aria-label',(expanded?'收起':'展开')+'项目对话：'+name);toggle.setAttribute('aria-expanded',String(expanded));toggle.setAttribute('aria-controls','ch-folder-'+p.project_id);
            toggle.setAttribute('aria-describedby',b.id);
            const head=E('div','ch-folder-heading');head.append(toggle,b,rowMenu('项目操作：'+name,()=>renameProject(p.project_id,name),'最近活动：'+timeLabel(p.activity_at)+'；项目编号：'+p.project_id,null,()=>deleteProject(p.project_id,name)));
            const children=E('div','ch-folder-conversations');children.id='ch-folder-'+p.project_id;children.hidden=!expanded;children.setAttribute('role','group');children.setAttribute('aria-label',name+'的对话'+(sameName?' · '+p.project_id.slice(-6):''));
            row.append(head,children);target.append(row);if(expanded){paintFolder(p.project_id);if(!g.folders.has(p.project_id))loadFolder(p.project_id);}
        }
        if(!rows.length)target.append(E("p","ch-side-empty",q ? "没有匹配项目" : "尚无项目，首次发送后创建"));
        const expand=$("ch-project-expand");expand.hidden=!g.projectExpanded && g.projectNext===null;expand.textContent=g.projectExpanded ? "收起项目" : "展开更多";expand.setAttribute("aria-expanded",String(g.projectExpanded));
        if(g.projectExpanded && g.projectNext!==null)target.append(button("加载更多项目",()=>projects({append:true}),"ch-side-link"));
        if(focusedToggle)[...target.querySelectorAll('.ch-folder')].find(n=>n.dataset.projectId===focusedToggle)?.querySelector('.ch-folder-toggle')?.focus({preventScroll:true});
    }
    function toggleFolder(pid){
        if(g.expandedFolders.has(pid))g.expandedFolders.delete(pid);else g.expandedFolders.add(pid);
        store.set('sra.ch.expandedFolders',[...g.expandedFolders].slice(-30));paintProjects();
    }
    function paintFolder(pid){
        const target=$('ch-folder-'+pid);if(!target||!g.expandedFolders.has(pid))return;
        const data=g.folders.get(pid),route=g.app.getRoute();target.replaceChildren();target.setAttribute('aria-busy',String(!!data?.loading));
        if(!data||data.loading&&!data.loaded)target.append(E('p','ch-side-caption','正在读取项目对话…'));
        if(data?.loaded){
            const duplicates=new Map();for(const c of data.rows)duplicates.set(c.title,(duplicates.get(c.title)||0)+1);
            const pinned=g.pinnedConversation,rows=pinned?.project_id===pid&&pinned.conversation_id===route.conversationId&&!data.rows.some(c=>c.conversation_id===pinned.conversation_id)?[pinned,...data.rows]:data.rows;
            for(const c of rows){
                const row=E('div','ch-folder-chat');row.dataset.projectId=pid;row.dataset.conversationId=c.conversation_id;
                const open=iconButton(c.title,()=>g.app.navigate({projectId:pid,conversationId:c.conversation_id,page:'dashboard'}),'ch-conversation-link','conversation');
                const selected=route.projectId===pid&&route.conversationId===c.conversation_id;open.classList.toggle('selected',selected);if(selected)open.setAttribute('aria-current','page');
                open.title=c.title+' · '+projectName(pid)+' · '+timeLabel(c.updated_at);
                if(selected)open.append(E('small','ch-folder-current','当前对话'));
                if(duplicates.get(c.title)>1)open.append(E('small','ch-project-disambiguator',timeLabel(c.updated_at)+' · '+c.conversation_id.slice(-6)));
                row.append(open,rowMenu('对话操作：'+c.title,()=>renameConversation(pid,c.conversation_id,c.title),'所属项目：'+projectName(pid)+'；对话标识：'+c.conversation_id.slice(-6),()=>openMove(pid,c.conversation_id,c.title)));target.append(row);
            }
            if(!data.rows.length)target.append(E('p','ch-side-empty','尚无对话；明确发送后才保存。'));
        }
        if(data?.error){target.append(E('p','ch-side-error','项目对话读取失败：'+data.error),button('重试读取项目对话',()=>loadFolder(pid,{append:!!data.loaded}),'ch-side-link'));}
        else if(data?.loaded&&data.next!==null){const more=button(data.loading?'正在读取…':'加载更多项目对话',()=>loadFolder(pid,{append:true}),'ch-side-link');more.disabled=data.loading;target.append(more);}
        if(data?.loaded){const refresh=button('刷新项目对话',()=>loadFolder(pid),'ch-side-link ch-folder-refresh');refresh.disabled=data.loading;target.append(refresh);}
        target.append(button('在本项目新建对话',()=>g.app.navigate({projectId:pid,conversationId:null,page:'dashboard'}),'ch-side-link ch-folder-new'));
        const selected=target.querySelector('.ch-conversation-link[aria-current=page]'),key=pid+'/'+route.conversationId;
        if(selected?.getClientRects().length&&g.revealedFolderConversation!==key){selected.scrollIntoView({block:'nearest'});g.revealedFolderConversation=key;}
    }
    async function loadFolder(pid,{append=false}={}){
        let data=g.folders.get(pid);if(data?.loading||append&&data?.next===null)return;
        if(!data){data={rows:[],next:null,loaded:false};g.folders.set(pid,data);}
        const offset=append?data.next:0;data.loading=true;data.error=null;paintFolder(pid);
        try{
            await capabilities();const result=await request(`/api/projects/${encodeURIComponent(pid)}/conversations?limit=5&offset=${offset||0}`);
            if(g.folders.get(pid)!==data)return;
            if(result.conversations.some(c=>c.project_id!==pid))throw new Error('会话归属不匹配，请重新读取。');
            data.rows=[...new Map((append?[...data.rows,...result.conversations]:result.conversations).map(c=>[c.conversation_id,c])).values()];data.next=result.next_offset;data.loaded=true;
        }catch(e){if(g.folders.get(pid)===data)data.error=textError(e);}
        finally{if(g.folders.get(pid)===data){data.loading=false;paintFolder(pid);}}
    }
    function invalidateFolder(pid){g.folders.delete(pid);paintProjects();}
    async function recentConversations(offset=0){
        const ticket=++g.recentTicket,target=$("ch-conversations");
        if(!g.recentLoaded)target.replaceChildren(E("p","ch-side-caption","正在读取最近对话…"));
        const selected=g.app.getRoute();
        const query=$('ch-conversation-search').value.trim();
        const limit=offset?5:Math.min(50,g.recentWindow || 5);
        try{await catalogCapability();const data=await request(`/api/conversations/recent?limit=${limit}&offset=${offset}&q=${encodeURIComponent(query)}&include_project_id=${encodeURIComponent(selected.projectId || "")}&include_conversation_id=${encodeURIComponent(selected.conversationId || "")}`);if(ticket!==g.recentTicket)return;
            g.recentLoaded=true;g.recent=offset ? [...g.recent,...data.conversations] : data.conversations;g.recentNext=data.next_offset;g.pinnedConversation=data.current_conversation;target.replaceChildren();
            g.recentWindow=Math.min(50,Math.max(5,g.recent.length));
            const route=g.app.getRoute();
            let displayed=[...new Map(g.recent.map(c=>[`${c.project_id}/${c.conversation_id}`,c])).values()];
            if(!query && !offset && data.current_conversation && !displayed.some(c=>c.project_id===route.projectId && c.conversation_id===route.conversationId))displayed=[...displayed.slice(0,limit-1),data.current_conversation];
            for(const c of displayed){
                const row=E("div","ch-conversation-row");row.dataset.conversationId=c.conversation_id;row.dataset.projectId=c.project_id;
                const open=iconButton(c.title,()=>g.app.navigate({projectId:c.project_id,conversationId:c.conversation_id,page:"dashboard"}),"ch-conversation-link",'conversation');open.classList.toggle("selected",c.project_id===route.projectId && c.conversation_id===route.conversationId);if(c.project_id===route.projectId&&c.conversation_id===route.conversationId)open.setAttribute('aria-current','page');open.title=`${c.title} · ${c.project_name} · ${timeLabel(c.updated_at)}`;
                const sameProjectName=new Set([...g.projects.filter(p=>(p.display_name||p.topic)===c.project_name).map(p=>p.project_id),...displayed.filter(other=>other.project_name===c.project_name).map(other=>other.project_id)]).size>1;
                row.append(open,E("small","ch-project-context",c.project_name+(sameProjectName?' · '+c.project_id.slice(-6):'')),rowMenu('对话操作：'+c.title,()=>renameConversation(c.project_id,c.conversation_id,c.title),'所属项目：'+c.project_name+'；最近更新：'+timeLabel(c.updated_at)+'；项目标识：'+c.project_id.slice(-6),()=>openMove(c.project_id,c.conversation_id,c.title)));target.append(row);
            }
            if(!g.recent.length)target.append(E("p","ch-side-empty",query?'没有匹配的对话':'尚无对话，首次发送后保存。'));
            if(data.next_offset!==null)target.append(button("查看更多对话",()=>recentConversations(data.next_offset),"ch-side-link ch-more-conversations"));
            $('ch-conversation-collapse').hidden=g.recent.length<=5;
            if(data.unavailable_projects?.length)target.append(E("small","ch-side-caption",`${data.unavailable_projects.length} 个项目数据暂不可读，可到项目管理核对；未自动修复。`));
            paintProjects();
        }catch(e){if(ticket===g.recentTicket)target.replaceChildren(E("p","ch-side-error",e.message),button("重试读取",()=>recentConversations(),"ch-side-link"));}
    }
    async function conversations(pid,offset=0,ticket=null){
        g.sidePid=pid;
        if(ticket===null)ticket=++g.sideTicket;
        const view=g.v,target=view?.r.projectConversations;
        if(!pid || !target || !current(view) || view.cid || view.pid!==pid)return;
        if(!offset)target.replaceChildren(E("p","muted","项目内对话"));
        try{
            await capabilities();
            const data=await request(`/api/projects/${encodeURIComponent(pid)}/conversations?limit=8&offset=${offset}`);
            if(ticket!==g.sideTicket || !current(view) || view.pid!==pid)return;
            target.querySelector(".ch-more-conversations")?.remove();
            for(const c of data.conversations){
                if([...target.querySelectorAll('.ch-conversation-row')].some(row=>row.dataset.conversationId===c.conversation_id))continue;
                const row=E("div","ch-conversation-row");
                row.dataset.conversationId=c.conversation_id;
                const open=iconButton(c.title,()=>g.app.navigate({projectId:pid,conversationId:c.conversation_id,page:"dashboard"}),"ch-conversation-link",'conversation');
                open.title=c.title+' · '+timeLabel(c.updated_at);open.classList.toggle("selected",c.conversation_id===g.app.getRoute().conversationId);
                const time=E("small","",new Date(c.updated_at).toLocaleString("zh-CN",{month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit"}));
                const rename=button("重命名",()=>renameConversation(pid,c.conversation_id,c.title),"ch-side-rename");rename.setAttribute("aria-label",`重命名对话：${c.title}`);
                row.append(open,time,rename);target.append(row);
            }
            if(!data.conversations.length && !offset)target.append(E("p","muted","还没有对话。点击开始讨论，首次发送后才保存。"));
            if(data.next_offset!==null)target.append(button("更多对话",()=>conversations(pid,data.next_offset,ticket),"ch-side-link ch-more-conversations"));
        }catch(e){if(ticket===g.sideTicket && current(view))target.append(E("p","ch-warning",textError(e)),button("重试读取",()=>conversations(pid)));}
    }
    async function renameConversation(pid,cid,title){
        const value=window.prompt("重命名对话（不改变研究问题或进度）",title);if(!value?.trim())return;
        try{const data=await request(`/api/projects/${encodeURIComponent(pid)}/conversations/${encodeURIComponent(cid)}`,{method:"PATCH",body:{title:value.trim()}});if(g.v?.cid===cid && g.v.pid===pid){g.v.meta=data.conversation;paintHeader(g.v);}invalidateFolder(pid);conversations(g.app.getRoute().projectId);recentConversations();}
        catch(e){if(g.v)fail(g.v,e);}
    }
    const deletingProjects=new Set();
    async function deleteProject(pid,name){
        if(!pid||deletingProjects.has(pid))return;
        if(!window.confirm(`删除项目“${name}”？\n将移除该项目及其对话、资料的列表入口，并移入本机可恢复归档，不直接抹除文件。运行中或待确认的项目会由服务端阻止删除。\n未发送草稿仍保留在本账号浏览器中；请先另存重要输入。`))return;
        if(current(g.v))saveDraft(g.v);
        deletingProjects.add(pid);
        try{
            const result=await request(`/api/projects/${encodeURIComponent(pid)}`,{method:'DELETE'});
            if(result.project_id!==pid||result.deleted!==true)throw new Error('删除结果未能核对，请刷新项目列表确认；不会自动重复删除。');
            g.folders.delete(pid);g.expandedFolders.delete(pid);
            if(g.app.getRoute().projectId===pid)g.app.navigate({projectId:null,conversationId:null,page:'dashboard'});
            await projects();await recentConversations();
        }catch(e){const message=e.status?e.message:'删除结果未确认，请刷新项目列表核对后再操作；未自动重试。';window.alert(message);}
        finally{deletingProjects.delete(pid);}
    }
    async function renameProject(pid,title){const name=window.prompt('修改项目显示名称（不改变研究主题与主线）',title);if(!name?.trim())return;try{await request(`/api/projects/${encodeURIComponent(pid)}/identity`,{method:'PATCH',body:{display_name:name.trim()}});await projects();recentConversations();}catch(e){if(g.v)fail(g.v,e);}}
    function rich(text,cls="ch-rich"){
        const node=E("div",cls);window.SRA_DOCUMENT.render(node,text || "").catch(()=>{node.textContent=text || "";});return node;
    }
    function merge(v,rows){
        const map=new Map(v.messages.map(m=>[m.message_id,m]));
        for(const m of rows){if(m.optimistic && [...map.values()].some(old=>!old.optimistic && old.role==="user" && old.request_id===m.request_id))continue;if(m.request_id){for(const [id,old] of map)if(old.optimistic && old.request_id===m.request_id)map.delete(id);}map.set(m.message_id,{...map.get(m.message_id),...m});}
        v.messages=[...map.values()].sort((a,b)=>(a.seq ?? Number.MAX_SAFE_INTEGER)-(b.seq ?? Number.MAX_SAFE_INTEGER));
    }
    /* 消息卡片底部的「本轮消耗」。
     *
     * 三种计费模式说三种话，不能一律显示「消耗 N 点」：
     *   site         —— 扣本站科研点，显示数字与余额
     *   own_key      —— 花用户自己的 TokenDance 余额，本站点数不动
     *   own_endpoint —— 花用户自己的第三方接口额度，同理
     * 后两种显示 0 点，如果不说清楚，用户会以为系统没记账或者记漏了。
     *
     * 折叠成 details 而不是直接铺开：多数人只想知道"这次花了多少"，
     * token 数、调用次数属于核对时才看的东西，不该占首屏的注意力。
     */
    function billingNote(b){
        const wrap=E("details","ch-billing");
        const summary=E("summary","ch-billing-summary");
        const credits=Number(b.credits)||0;
        if(b.billing_mode==="own_endpoint"){
            summary.append(E("span","ch-billing-credits ch-billing-own","未扣本站科研点"));
            summary.append(E("small","","走你自己的接口"));
        }else if(b.billing_mode==="own_key"){
            summary.append(E("span","ch-billing-credits ch-billing-own","未扣本站科研点"));
            summary.append(E("small","","走你自己的密钥"));
        }else{
            summary.append(E("span","ch-billing-credits",credits>0?`本次消耗 ${credits.toLocaleString("zh-CN")} 科研点`:"本次未扣科研点"));
            if(typeof b.balance==="number"){
                summary.append(E("small",`余额 ${b.balance.toLocaleString("zh-CN")} 点`));
            }
            // 余额不够付清这一笔：必须明说，否则用户看到的消耗数字比实际便宜，
            // 以为一切正常，下次对话才发现余额没了。
            if(b.shortfall>0){
                summary.append(E("small","ch-billing-short",`余额不足，未收足 ${b.shortfall.toLocaleString("zh-CN")} 点`));
            }
        }
        wrap.append(summary);
        // 明细：模型、输入/输出 token、调用次数。缺哪项就不显示哪项，
        // 免得出现「token 未知」这种更让人疑惑的行。
        const rows=[];
        if(b.model)rows.push(["模型",b.model]);
        if(typeof b.prompt_tokens==="number"||typeof b.completion_tokens==="number"){
            rows.push(["Token",`输入 ${b.prompt_tokens||0} · 输出 ${b.completion_tokens||0}`]);
        }
        if(b.calls>1)rows.push(["模型调用",`${b.calls} 次`]);
        if(b.note)rows.push(["说明",b.note]);
        if(rows.length){
            const list=E("dl","ch-billing-detail");
            for(const [key,value] of rows){list.append(E("dt","",key),E("dd","",String(value)));}
            wrap.append(list);
        }
        return wrap;
    }
    function paintMessages(v,{initial=false,prepend=false,force=false}={}){
        if(!current(v))return;
        const box=v.r.messages, top=box.scrollTop, height=box.scrollHeight, near=height-top-box.clientHeight<85;
        const signature=JSON.stringify([v.messages,v.requests,v.material?.workspace?.revision,v.material?.workflow?.flow,v.material?.papers,v.suggestions,v.busy,v.remoteBusy,v.actionBusy,v.optionSending,v.adopting,v.teachingState]);
        if(v.messageSignature===signature && !force && !initial && !prepend)return;
        v.messageSignature=signature;
        const last=v.messages.at(-1),newReport=last?.research_task_id && !v.reportSeen?.has(last.message_id);
        v.reportSeen=v.reportSeen || new Set();for(const m of v.messages)if(m.research_task_id)v.reportSeen.add(m.message_id);
        v.taskDisplay=v.taskDisplay || new Map();box.querySelectorAll('.ch-task-card').forEach(n=>v.taskDisplay.set(n.dataset.taskId,{open:n.open,details:n.querySelector('.ch-task-diagnostics')?.open,source:n.querySelector('.ch-task-detail')?.open}));
        const openGaps=new Set([...box.querySelectorAll('[data-gap-key][open]')].map(n=>n.dataset.gapKey));
        box.replaceChildren();
        v.r.welcome.hidden=v.messages.length>0 || !!v.pid;v.root.classList.toggle("has-messages",v.messages.length>0);
        v.r.earlier.hidden=v.before===null;v.r.earlier.disabled=v.loadingEarlier;
        for(const m of v.messages){
            const card=E("article",`ch-message ch-message-${m.role}`);card.dataset.messageId=m.message_id;
            if(m.request_id)card.dataset.requestId=m.request_id;
            if(m.seq)card.dataset.seq=m.seq;
            const heading=E("div","ch-message-heading");
            if(m.role==="assistant") {const av=E("span","rg-avatar rg-avatar-message");const img=E("img");img.src="/static/assets/research-guide.png";img.alt="";av.append(img);heading.append(av);}
            const materialLabel=m.reading_materials?.length ? (m.reading_basis_changed===false?'按本轮提供的材料':'生成时的材料 · 请核对') : m.research_gaps?.length ? (m.research_gap_basis_changed===false?'按本轮提供的材料':'生成时的材料 · 请核对') : "基于当前项目材料";
            heading.append(E("strong","",m.role==="user" ? "你" : "科研指导"),E("small","",m.historical_project_context ? '历史讨论 · 原项目：'+m.history_project_name+' · '+m.history_project_id.slice(-6) : m.content_source==="teaching_case" ? "案例讲解" : m.research_task_id && m.mode==="rules" ? "规则目录整理 · 非模型内容综合" : m.mode==="rules" ? "规则指导 · 未调用模型" : m.role==="assistant" ? materialLabel : ""));
            const containsPlan=(m.suggestion_ids||[]).some(sid=>v.suggestions.some(s=>s.suggestion_id===sid&&s.plan));
            if(containsPlan && (v.material?.teaching || m.content.length>600)){card.append(heading,E('p','','方案草案已整理。请打开完整方案核对方法、依据与条件，再决定是否采纳。'));const original=E('details','ch-original-response');original.append(E('summary','','查看原回复与完整说明'),rich(visibleContent(v,m.content)));card.append(original);}else card.append(heading,rich(m.research_task_id ? m.content : visibleContent(v,m.content)));
            if(m.billing)card.append(billingNote(m.billing));
            if(m.direction_discovery)card.append(directionCards(v,m));
            if(m.delivery_warnings?.length){const warning=E('details','ch-delivery-warning');warning.append(E('summary','',m.delivery_warnings.some(n=>n.includes('推荐说明'))?'回答已保存，部分推荐说明已省略':'回答已保存，部分操作未提供'));for(const note of m.delivery_warnings)warning.append(E('p','',note));card.append(warning);}
            const proposals=(m.suggestion_ids || []).map(id=>v.suggestions.find(s=>s.suggestion_id===id)).filter(Boolean);
            const linkedGaps=new Set(proposals.filter(s=>s.gap_snapshot).map(s=>s.gap_link.gap_index));
            const gaps=m.research_gaps || [];
            for(const [index,gap] of gaps.entries()){
                if(!linkedGaps.has(index))card.append(gapEvidence(v,gap,{
                    key:m.message_id+':'+index,
                    messageId:m.message_id,gapIndex:index,
                    historical:m.historical_project_context,
                    stale:m.research_gap_basis_changed!==false,
                }));
            }
            const singleCandidate=proposals.filter(s=>s.kind==='question' && !s.applied_item_id && proposalUsable(v,s)).length===1;
            for(const s of proposals){
                if(s.kind==="plan" && s.plan)card.append(planPreview(v,s));
                if(s.kind==="question")card.append(questionCard(v,s,{primary:singleCandidate}));
            }
            if(m.reading_materials?.length){
                card.append(paperReadingDetails(v,m));
                if(m.role==="assistant" && /^### (两篇论文对照|全文阅读)\n/.test(m.content))bindComparisonSources(v,card,m);
            }
            if(m.role==="assistant" && m.questions?.length){const questions=E("section","ch-guide-questions");questions.setAttribute("aria-label","需要你确认的问题");questions.append(E("small","","需要你确认"));for(const q of m.questions)questions.append(E("p","",q));card.append(questions);}
            const references=v.material?.teaching && m.cited_paper_ids?.length ? E("details","case-citations") : card;
            if(references!==card){references.append(E("summary","",`引用资料 · ${m.cited_paper_ids.length} 篇（已准备好）`));card.append(references);}
            const gapPapers=new Set([...gaps.flatMap(gap=>gap.sources.map(source=>source.paper_id)),
                ...(m.reading_materials||[]).map(p=>p.paper_id)]);
            for(const id of m.cited_paper_ids || []){if(gapPapers.has(id))continue;const frozen=(m.report_citations||[]).find(p=>p.paper_id===id);references.append(button(`引用${frozen?' ['+frozen.number+']':''}：${frozen?.title || v.material?.papers?.find(p=>p.paper_id===id)?.title || '查看来源'}`,()=>openMaterial(v,"papers",id),"ch-citation"));}
            if(m.research_task_id && m.report_version){
                const controls=E('div','ch-task-controls');
                controls.append(button('打开完整报告',()=>openMaterial(v,'report',m.research_task_id,m.report_version),'ch-text-button'));
                const a=E('a','ch-text-button','保存文献目录');a.href=BASE+`/api/projects/${encodeURIComponent(v.pid)}/research-tasks/${encodeURIComponent(m.research_task_id)}/export?version=${m.report_version}&catalog=true`;a.setAttribute('download','');controls.append(a);
                controls.append(button('查看任务详情',()=>{const task=v.r.messages.querySelector(`.ch-task-card[data-task-id="${CSS.escape(m.research_task_id)}"]`);if(task){task.open=true;const detail=task.querySelector('.ch-task-diagnostics');if(detail)detail.open=true;task.scrollIntoView({block:'nearest'});}},'ch-text-button'));
                card.append(controls);
            }
            if(m.role==="assistant"){
                const replies=m.suggested_replies || [];
                const actions=(m.actions || []).filter(a=>a.enabled!==false && !m.historical_project_context);
                const extraReferences=new Set(actions.filter(a=>a.type==='view_references').flatMap(a=>a.paper_ids || []));
                for(const id of m.cited_paper_ids || [])extraReferences.delete(id);
                for(const id of extraReferences){
                    const paper=v.material?.papers?.find(p=>p.paper_id===id);
                    if(paper)references.append(button('查看资料：'+paper.title,()=>openMaterial(v,'papers',id),'ch-citation'));
                }
                const search=m===v.messages.at(-1) && g.cap?.research_search && latestSearch(v);
                if(search)card.append(searchButton(v,search,origin=>runSearchAction(v,m,search,origin)));
                if(replies.length){const group=E("div","ch-reply-options");
                    for(const option of replies){const b=button(option.label,()=>chooseReply(v,m,option),"ch-reply-option");
                        if(option.explanation)b.append(E("small","ch-option-expectation",option.explanation));
                        b.append(E("span","ch-option-content","发送："+option.content));
                        b.disabled=v.busy || v.remoteBusy || v.optionSending || !v.writable;group.append(b);}card.append(group);}
            }
            if(m.role==="user" && m.request_id){
                const req=v.requests[m.request_id], status=req?.status || m.request_status;
                if(status && status!=="completed"){
                    const labels={creating:"正在建立项目与会话，尚未提交模型",processing:"处理中，可切换会话或离开页面",failed:"生成失败",interrupted:"原处理已中断",unknown:"响应未确认，请核对原请求",not_submitted:"尚未提交成功"};
                    const statusNode=E("div","ch-request-status",labels[status] || status);statusNode.setAttribute("role","status");
                    const audit=req?.callAudit?.entries || [],phase=audit.filter(e=>e.event==="phase" && e.outcome==="processing").at(-1);
                    if(status==="processing" && phase)statusNode.append(E("p","",({generation:phase.kind==='plan' ? "正在等待方案草案返回；可离开页面，之后查看原请求" : "正在等待科研指导回复；可离开页面，之后查看原请求",validation:"已收到回复，正在核对结构与依据",saving:"正在保存已校验的回复与草案；不会自动采纳"})[phase.name] || (phase.name.startsWith('condition_repair:') ? "正在重新核对方案条件（最多一次修复）" : "正在处理已保存请求")));
                    if(audit.length){const detail=E("details");detail.append(E("summary","","调用与耗时记录"));for(const e of audit.filter(e=>e.event==="network" || e.event==="phase"))detail.append(E("p","small",`${e.event==="network"?'实际请求':'处理步骤'} · ${e.name} · ${e.outcome} · ${e.elapsed_ms==null?'尚未结束':(e.elapsed_ms/1000).toFixed(2)+'秒'}${e.event==='network'?' · token '+(e.usage?.total_tokens ?? '未知')+' · 费用 '+(e.cost ?? '未知'):''}`));statusNode.append(detail);}
                    if(req?.error || m.error)statusNode.append(E("p","",req?.error || m.error));
                    if(g.cap?.call_audit && !audit.length && ["failed","interrupted","processing"].includes(status))statusNode.append(button("核对状态与调用记录",()=>checkRequest(v,m.request_id)));
                    const failure=req?.failure;
                    if(failure?.notice)statusNode.append(E('p','small',failure.notice));
                    if(failure && ["failed","interrupted"].includes(status)){
                        const used=failure.model_attempts_used,limit=failure.model_attempts_limit;
                        statusNode.append(E("p","small",`模型网络尝试：${used}/${limit}；剩余 ${failure.model_attempts_remaining} 次。`));
                        if(failure.retry_after_seconds)statusNode.append(E("p","small",`请等待约 ${Math.ceil(failure.retry_after_seconds)} 秒后核对状态。`));
                    }
                    if(["failed","interrupted"].includes(status) && failure?.can_retry)statusNode.append(button("重试此消息",()=>retry(v,m.request_id)));
                    if(failure?.can_restart)statusNode.append(button("重新发起本次生成",()=>restartRound(v,m.request_id),"btn btn-secondary"),E("p","small","将再次调用模型，可能产生费用；保留原失败记录与正式方案。"));
                    const child=req?.recovery_request_id;
                    if(child){const round=v.requests[child];statusNode.append(E("p","small",`新一轮处理：${round?.status || "待核对"}。原请求仍保留为失败。`));if(round?.failure?.can_retry)statusNode.append(button("重试新一轮",()=>retry(v,child)));}
                    if(["unknown","not_submitted"].includes(status)){
                        statusNode.append(button("查询原请求",()=>checkRequest(v,m.request_id)));
                        if(v.pending?.body.request_id===m.request_id)statusNode.append(button("用原请求重新提交",()=>resend(v)));
                    }
                    card.append(statusNode);
                }
            }
            window.SRA_TEACHING?.message(v,m,card);
            box.append(card);
        }
        paintTasks(v);
        for(const detail of box.querySelectorAll('[data-gap-key]'))detail.open=openGaps.has(detail.dataset.gapKey);
        const recommendation=last?.direction_discovery;
        const anchor=recommendation && (recommendation.official_challenges || recommendation.candidates?.length);
        const firstView=anchor && v.lastRecommendation!==last.message_id;
        if(anchor)v.lastRecommendation=last.message_id;
        if(((newReport && (initial || near)) || (anchor && (initial || firstView))) && !prepend){
            const lead=box.querySelector(`[data-message-id="${CSS.escape(last.message_id)}"]`);
            if(lead)box.scrollTop+=lead.getBoundingClientRect().top-box.getBoundingClientRect().top-8;
        }
        else if(anchor && !prepend)box.scrollTop=top;
        else if(initial || force || (near && !prepend))box.scrollTop=box.scrollHeight;
        else if(prepend)box.scrollTop=top+(box.scrollHeight-height);
        else {box.scrollTop=top;v.r.latest.hidden=false;}
    }
    async function pageMessages(v,{earlier=false,replace=false}={}){
        if(!v.cid)return;
        const ticket=v.pageTicket=(v.pageTicket || 0)+1;
        const suffix=earlier ? `?limit=30&before=${v.before}` : "?limit=30&tail=true";
        if(earlier){v.loadingEarlier=true;v.r.earlier.disabled=true;}
        try{const data=await request(path(v,"/messages")+suffix,{signal:v.reads.signal});if(!current(v) || ticket!==v.pageTicket)return;
            if(replace){const end=Math.max(0,...data.messages.map(m=>m.seq || 0));v.messages=v.messages.filter(m=>m.optimistic || m.seq>end);}
            merge(v,data.messages);v.before=data.next_before;paintMessages(v,{initial:!earlier,prepend:earlier});
            for(const m of data.messages)if(m.request_id && ["processing","failed","interrupted"].includes(m.request_status))v.requests[m.request_id]={...v.requests[m.request_id],status:m.request_status,error:m.error};
            for(const m of data.messages)if(m.role==="user" && m.request_id && ["failed","interrupted"].includes(m.request_status))await checkRequest(v,m.request_id,true);
            paintMessages(v);schedule(v);
        }catch(e){if(e.name!=="AbortError")fail(v,e);}finally{v.loadingEarlier=false;if(current(v))v.r.earlier.disabled=false;}
    }
    async function newMessages(v){
        let last=Math.max(0,...v.messages.map(m=>m.seq || 0));
        for(let i=0;i<10;i++){
            const data=await request(path(v,"/messages")+`?limit=100&after=${last}`,{signal:v.reads.signal});if(!current(v))return;
            merge(v,data.messages);if(data.next_after===null)break;last=data.next_after;
        }
        paintMessages(v);
        // 消息里带了本轮结算结果，说明科研点已经扣过了：
        // 立刻刷一次徽章，别让用户等到下次开抽屉才看到余额变化。
        // 只在这批新消息里真出现 billing 时才拉，避免每轮都多一个请求。
        if(v.messages.some(m=>m.billing))window.SRA_CREDITS?.refresh?.();
    }
    async function refreshMaterials(v,{append=false}={}){
        if(!v.pid)return;
        const ticket=v.materialRead=(v.materialRead || 0)+1;
        const data=await request(`/api/projects/${encodeURIComponent(v.pid)}/workspace?include_chat=false`,{signal:v.reads.signal});
        if(!current(v)||ticket<(v.materialApplied || 0))return;
        if(v.cid){const suggestions=await request(path(v,"/suggestions")+`?limit=30&recent=true&offset=${append ? v.suggestionOffset : 0}`,{signal:v.reads.signal});if(!current(v)||ticket<(v.materialApplied || 0))return;v.suggestions=append ? [...v.suggestions,...suggestions.suggestions] : suggestions.suggestions;v.suggestionOffset=suggestions.next_offset;}
        v.material=data;v.materialApplied=ticket;
        window.dispatchEvent(new CustomEvent("sra:workspace-loaded",{detail:{projectId:v.pid,counts:data.counts,paper_count:data.papers?.length,material_counts:data.material_counts,workflow:data.workflow}}));
        const chosen=v.r.planQuestion.value;
        v.r.planQuestion.replaceChildren(new Option("选择本次方案对应的问题（不改变主线）",""));
        for(const q of data.workflow?.flow?.questions || [])v.r.planQuestion.add(new Option(q.title+(q.needs_review ? "（需复核）" : ""),q.item_id));
        if(chosen && ![...v.r.planQuestion.options].some(o=>o.value===chosen)){
            const missing=new Option('原选问题已失效，请核对',chosen);missing.disabled=true;v.r.planQuestion.add(missing);
        }
        v.r.planQuestion.value=chosen || data.workflow?.flow?.question?.item_id || "";
        const eligibility=()=>{const q=(data.workflow?.flow?.questions||[]).find(q=>q.item_id===v.r.planQuestion.value);v.r.preparePlan.disabled=!questionUsable(v,q);v.r.planEligibility.textContent=v.r.preparePlan.disabled?'请先核对并确认可用的研究问题。':'发送后生成待审阅草案。正式方案仍需你采纳。';};eligibility();v.r.planQuestion.onchange=eligibility;
        paintHeader(v);paintMaterials(v);
        if(v.cid){
            const ids=v.messages.filter(m=>m.actions?.length || m.research_gaps?.length || m.reading_materials?.length).slice(-100).map(m=>m.message_id);
            if(ids.length){
                const result=await request(path(v,"/guidance-actions")+`?message_ids=${encodeURIComponent(ids.join(','))}`,{signal:v.reads.signal});
                if(!current(v)||ticket!==v.materialApplied)return;
                for(const m of v.messages){
                    if(result.actions[m.message_id])m.actions=result.actions[m.message_id];
                    const stale=result.research_gap_basis_changed?.[m.message_id];
                    if(typeof stale==='boolean')m.research_gap_basis_changed=stale;
                    const readingStale=result.reading_basis_changed?.[m.message_id];
                    if(typeof readingStale==='boolean')m.reading_basis_changed=readingStale;
                }
            }
        }
        paintMessages(v);
        await window.SRA_TEACHING?.refresh(v);
        await loadResearchRoute(v);
    }
    async function downloads(v,{append=false}={}){
        if(!current(v) || !v.pid)return;
        const ticket=v.downloadTicket=(v.downloadTicket || 0)+1,box=v.r.downloadBody;
        if(!append){box.replaceChildren(E("p","muted","正在核对当前项目的真实产物…"));v.exports=[];}
        try{await catalogCapability();const data=await request(`/api/projects/${encodeURIComponent(v.pid)}/exports?limit=30&offset=${append ? v.exportNext : 0}${v.cid ? '&conversation_id='+encodeURIComponent(v.cid) : ''}`,{signal:v.reads.signal});if(!current(v) || ticket!==v.downloadTicket)return;
            v.exports=append ? [...v.exports,...data.entries] : data.entries;v.exportNext=data.next_offset;box.replaceChildren(E("p","muted small",data.scope));
            if(!v.exports.length)box.append(E("p","ch-export-empty","当前项目还没有可下载产物。讨论、浏览或展开菜单不会生成文件。"));
            for(const [key,title] of [["current","当前方案与材料"],["other","其他已有产物与版本"],["history","历史产物（非本轮新增成果）"]]){
                const rows=v.exports.filter(e=>e.group===key);if(!rows.length)continue;
                const group=E(key==="current" ? "section" : "details","ch-export-group");group.append(E(key==="current" ? "h3" : "summary","",title));
                for(const entry of rows){const row=E("div","ch-export-row");row.dataset.exportKey=entry.key;
                    const rawVersion=entry.version || entry.label || "",recordId=entry.key.startsWith("plan:") ? entry.key.slice(5) : "";
                    const version=recordId && rawVersion.endsWith(" · "+recordId.slice(0,8)) ? rawVersion.slice(0,-11) : rawVersion;
                    row.append(E("strong","",`${entry.title} · ${version}`),E("small","",`${entry.status_label}${entry.recommended ? " · 当前有效版本" : ""}`));
                    if(recordId){const details=E("details","ch-export-detail");details.append(E("summary","","记录详情"),E("small","",`记录编号：${recordId}`));row.append(details);}
                    const controls=E("div","ch-export-actions"),format=E("select");format.setAttribute("aria-label",`导出格式：${entry.title}`);for(const fmt of entry.formats)format.add(new Option(fmt.toUpperCase(),fmt));
                    const link=E("a","btn btn-secondary btn-sm","下载");link.setAttribute("download","");const update=()=>{link.href=BASE+entry.url+`${entry.url.includes('?') ? '&' : '?'}format=${format.value}`;};update();format.onchange=update;
                    link.onclick=e=>{if(!current(v) || v.pid!==g.app.getRoute().projectId){e.preventDefault();return;}if(format.value!=="md" && format.value!=="json")notice(v,"Word/PDF 沿用原转换；复杂公式建议在方案页面预览并打印，不能保证所有公式格式。 ");};controls.append(format,link);row.append(controls);group.append(row);
                }box.append(group);
            }
            if(data.next_offset!==null)box.append(button("加载更多产物版本",()=>downloads(v,{append:true})));
            box.append(E("p","ch-export-notice",data.format_notice),button("打开方案与公式预览／打印",()=>g.app.navigate({page:"experiments"})));
        }catch(e){if(current(v) && e.name!=="AbortError")box.replaceChildren(E("p","ch-warning",textError(e)),button("重试读取产物",()=>downloads(v)));}
    }
    function placeDownloads(v){
        if(!current(v))return;
        if(window.innerWidth<=700){const top=v.root.querySelector('.ch-heading').getBoundingClientRect().bottom+4;v.r.downloadPanel.style.top=top+"px";v.r.downloadPanel.style.maxHeight=Math.max(90,v.r.form.getBoundingClientRect().top-top-8)+"px";}
        else {v.r.downloadPanel.style.top="";v.r.downloadPanel.style.maxHeight="";}
    }
    function selectMaterialTab(v,id,{reset=true}={}){
        if(!current(v))return;
        v.materialTab=id;
        for(const tab of v.r.materialTabs.children){const active=tab.dataset.tab===id;tab.setAttribute('aria-selected',String(active));tab.tabIndex=active?0:-1;}
        v.r.materialScroll.setAttribute('aria-labelledby','ch-tab-'+id);
        v.r.panel.querySelectorAll('[data-material-group]').forEach(n=>n.hidden=n.dataset.materialGroup!==id);
        if(reset)v.r.materialScroll.scrollTop=0;
    }
    function paintMaterials(v){
        if(!current(v))return;
        const signature=JSON.stringify([v.material?.workspace?.revision,v.material?.workspace?.brief,v.material?.workflow,v.material?.papers,v.suggestions,v.adopting,v.suggestionOffset,latestSearch(v)?.action_id]);
        if(v.materialSignature===signature)return;v.materialSignature=signature;
        const box=v.r.materialBody;
        const key=n=>n.dataset.gapKey?'gap:'+n.dataset.gapKey:n.dataset.planId?'plan:'+n.dataset.planId:n.dataset.suggestionId?'proposal:'+n.dataset.suggestionId:n.dataset.paperId?'paper:'+n.dataset.paperId:n.dataset.materialKind?'section:'+n.dataset.materialKind:(n.closest('[data-plan-id]')?.dataset.planId || '')+':'+n.querySelector('summary')?.textContent;
        const expanded=new Set([...box.querySelectorAll('details[open]')].map(key));
        // Adoption changes a draft's identity to its saved record. Keep the
        // reader open on that exact record, not on another candidate/version.
        for(const s of v.suggestions)if(s.applied_item_id&&expanded.has('plan:'+s.suggestion_id))expanded.add('plan:'+s.applied_item_id);
        const top=v.r.materialScroll.scrollTop;
        box.replaceChildren();
        if(!v.material){box.append(E("p","muted","首次发送后，这里会显示当前项目共享的研究材料。"));return;}
        const flow=v.material.workflow;
        const group=(n,id)=>{n.dataset.materialGroup=id;box.append(n);return n;};
        const background=E('section','ch-material-block');background.dataset.materialKind='background';background.append(E('h3','','项目背景'));
        window.SRA_PROJECT_BACKGROUND.view(background,{projectId:v.pid,workspace:v.material.workspace,app:g.app,onSaved:()=>{if(current(v))return refreshMaterials(v);}});group(background,'overview');
        const question=flow?.flow?.question;
        const questions=v.material.workspace.items.filter(i=>i.kind==='question');
        if(questions.length){
            const block=E('section','ch-material-block');block.dataset.materialKind='question';block.append(E('h3','','已保存研究问题'));
            for(const item of questions)block.append(questionCard(v,item,{material:true,currentQuestion:item===question || item.item_id===question?.item_id}));
            group(block,'overview');
        }
        const plan=flow?.flow?.plan;
        if(plan){const block=E('section','ch-material-block');block.dataset.materialKind='plan';block.append(E('h3','','当前正式方案'),E('strong','',plan.title),planReview(v,plan,false));group(block,'plans');}
        const papers=E("details","ch-material-block");papers.append(E("summary","",`论文与引用来源 · ${v.material.papers.length}`),E("p","muted","可选择至多 3 篇作为本次讨论参考；论文标题保留原文。"));
        papers.dataset.materialKind="papers";
        if(v.cid && g.cap?.research_search && !v.material.teaching && !latestSearch(v)){
            const search={topic:question?.title || v.material.project?.topic || ''};
            papers.append(searchButton(v,search,origin=>startFromCard(v,{content:'补充当前研究需要的文献。'},search,origin)));
        }
        if(v.cid && !v.material.teaching){
            const last=button('查看上次选段',()=>passageDialog(v,null,null,store.get(passageLastKey(v))),'ch-text-button ch-passage-last');
            last.disabled=!store.get(passageLastKey(v));papers.append(last);
        }
        for(const p of v.material.papers){const d=E("details","ch-paper-card");d.dataset.paperId=p.paper_id;d.append(E("summary","",p.title),E("p","muted small",`${(p.authors || []).join('、')} · ${p.year || '年份待核对'}`),E("p","",`资料范围：${p.reading_scope || p.scope}`));
            if(v.cid && !v.material.teaching)d.append(button('带我读这篇',()=>companionDialog(v,p),'ch-text-button'));
            if(p.abstract)d.append(E('small','muted',p.text_label),paperText(v,p.abstract,p.preview_version ? {
                paper_id:p.paper_id,source:'preview',version:p.preview_version,title:p.title,scope:p.text_label,
            } : null));
            else d.append(E('p','','没有已保存的文本预览。'));
            if(p.pages_without_text)d.append(E("p","ch-warning",`${p.pages_without_text} 页未提取到可用文字。`));if(p.relevance)d.append(E("p","",`与当前讨论的关系：${p.relevance}`));if(/^https?:\/\//i.test(p.url || '')){const a=E("a","","原始来源（外部链接，需要网络）");a.href=p.url;a.target="_blank";a.rel="noopener noreferrer";d.append(a);}
            d.append(p.has_uploaded_pdf ? button("打开原文",()=>openOriginal(v,p.paper_id),"ch-text-button") : E("p","muted small","尚无 PDF，可上传或关联"));
            const label=E("label","ch-paper","作为本次讨论参考");const input=E("input");input.type="checkbox";input.checked=v.paperIds.includes(p.paper_id);input.onchange=()=>{if(input.checked && v.paperIds.length>=3){input.checked=false;notice(v,"最多选择三篇参考论文。");return;}v.paperIds=input.checked ? [...v.paperIds,p.paper_id] : v.paperIds.filter(id=>id!==p.paper_id);saveDraft(v);paintPdfShortcut(v);};label.prepend(input);d.append(label);papers.append(d);}papers.open=true;
        paintPdfShortcut(v);
        if(v.material.papers.length || v.cid && store.get(passageLastKey(v)))group(papers,'papers');
        const reports=E('section','ch-material-block');reports.dataset.materialKind='reports';reports.append(E('h3','','研究现状报告'));group(reports,'papers');
        if(v.material.material_counts?.research_reports){reports.append(button('查看已保存报告',()=>loadMaterialReports(v),'ch-text-button'));}else reports.append(E('p','muted','尚无已保存报告。'));
        if(!v.material.papers.length && !v.material.material_counts?.research_reports){reports.replaceChildren(E('p','muted','还没有文献或报告，可以添加已有资料，或在对话中讨论检索需求。'),button('添加或查看资料',()=>{panel(v,false);v.r.import.click();}));}
        const sources=E("details","ch-material-block");sources.append(E("summary","",`已有材料 · ${flow?.materials?.length || 0}`));
        for(const source of flow?.materials || []){const d=E("details");d.append(E("summary","",source.title),rich(source.content || "可在研究方案或历史材料页面查看正文。"));sources.append(d);}if(flow?.materials?.length)group(sources,'papers');
        const proposals=v.suggestions.filter(s=>!s.applied_item_id);
        if(!flow?.flow?.plan && !proposals.some(s=>s.kind==='plan'))group(E('section','ch-material-empty','尚无正式方案或待审阅草案。先确认研究问题，再在对话中提出方案需求。'),'plans').append(button('回到对话',()=>{panel(v,false);v.r.input.focus();}));
        for(const s of proposals){const d=E("details","ch-proposal");d.dataset.suggestionId=s.suggestion_id;d.append(E("summary","",(s.kind==='plan'?'未采纳方案草案：':'待采纳草案：')+s.title));
            if(s.plan)d.append(planReview(v,s,true));else if(s.kind==='question')d.append(questionCard(v,s,{material:true}));else d.append(rich(visibleContent(v,s.content)));
            const stale=s.basis_changed!==false || !s.material_fingerprint, closed=["result","finding","outline"].includes(s.kind);
            if(!s.plan && s.kind!=='question'){const b=button(closed ? "历史建议，仅查看" : stale ? "依据待复核，请重新讨论" : "采纳到研究记录",()=>adopt(v,s.suggestion_id));b.disabled=closed || stale || v.adopting;d.append(b);}group(d,s.kind==='plan'?'plans':'overview');
        }
        if(v.suggestionOffset!==null)box.append(button("更多草案",()=>refreshMaterials(v,{append:true}).catch(e=>fail(v,e))));
        const history=(v.material.workspace?.items||[]).filter(i=>i.kind==='plan'&&i.item_id!==flow?.flow?.plan?.item_id);
        if(history.length){const versions=E('details','ch-material-block');versions.dataset.materialKind='history';versions.append(E('summary','','历史／其他方案版本 · '+history.length));for(const item of history){const d=E('section','ch-historical-plan');d.dataset.recordId=item.item_id;d.append(E('h3','',item.title),planReview(v,item,false));versions.append(d);}group(versions,'plans');}
        const extra=E("details","ch-material-block ch-material-shortcuts");extra.dataset.materialKind="shortcuts";extra.append(E("summary","","其他材料与详细页面"));
        const links=E("div","ch-material-links");
        for(const [label,page] of [["文献导入与浏览","papers"],["方案审阅与导出","experiments"],["历史结果与稿件","writing"],["研究现状","research-report"],["研究问题","gaps"],["待确认事项","human"]])links.append(button(label,()=>g.app.navigate({page})));
        extra.append(links);group(extra,'overview');
        box.querySelectorAll('details').forEach(n=>{n.open=expanded.has(key(n));});
        papers.open=true;selectMaterialTab(v,v.materialTab || 'overview',{reset:false});v.r.materialScroll.scrollTop=top;
        if(v.reportsVisible)loadMaterialReports(v).catch(e=>fail(v,e));
    }
    async function loadMaterialReports(v,{id=null,version=null,offset=0}={}){
        const pid=v.pid,ticket=v.reportTicket=(v.reportTicket||0)+1,box=v.r.materialBody.querySelector('[data-material-kind="reports"]');if(!box)return;
        v.reportsVisible=true;if(!offset)box.replaceChildren(E('h3','','研究现状报告'),E('p','muted','正在读取已保存报告…'));
        try{const data=await request(`/api/projects/${encodeURIComponent(pid)}/workspace/materials?kind=reports&limit=20&offset=${offset}`,{signal:v.reads.signal});if(!current(v)||v.pid!==pid||ticket!==v.reportTicket)return;
            // A message may refer to a report older than the first catalog page.
            // Read that exact task through its project/conversation-scoped API;
            // do not fetch all pages or infer a report from model text.
            if(id&&!data.entries.some(e=>e.task_id===id && (version===null || e.version===version))){
                const task=await request(path(v,'/research-tasks/'+encodeURIComponent(id)),{signal:v.reads.signal});if(!current(v)||v.pid!==pid||ticket!==v.reportTicket)return;
                if(!task.report)throw new Error('该任务尚无已保存报告，可返回原任务查看状态。');
                const selected=version===null ? task.report_versions?.at(-1) : task.report_versions?.find(e=>e.version===version);
                if(version!==null&&!selected)throw new Error('该报告版本不存在；未替换为其他版本。');
                const chosenVersion=selected?.version;
                data.entries.unshift({task_id:id,title:task.topic,status_label:selected?.status_label || task.status_label,version:chosenVersion,url:`/api/projects/${encodeURIComponent(pid)}/research-tasks/${encodeURIComponent(id)}/export`+(chosenVersion?'?version='+chosenVersion:'')});
            }
            if(!offset)box.replaceChildren(E('h3','','研究现状报告'));box.querySelector('.ch-more-reports')?.remove();
            for(const entry of data.entries){
                const row=E('details','ch-report-card');row.dataset.reportId=entry.task_id||entry.key;
                row.dataset.reportVersion=entry.version ?? '';
                row.append(E('summary','',entry.title+' · '+(entry.label||'已保存报告')+' · '+(entry.version?'v'+entry.version+' · ':'')+(entry.status_label||'')));
                const content=E('div');row.append(content);
                row.addEventListener('toggle',async()=>{
                    if(!row.open||row.dataset.loaded)return;
                    row.dataset.loaded='loading';content.textContent='正在读取此版本…';
                    try{
                        const r=await fetch(BASE+entry.url,{signal:v.reads.signal});if(!r.ok)throw new Error('报告读取失败，请关闭后展开重试');
                        const text=await r.text();if(!current(v)||!row.isConnected)return;
                        content.replaceChildren(rich(text));const a=E('a','ch-text-button','下载此版本（MD）');a.href=BASE+entry.url;a.setAttribute('download','');content.append(a);row.dataset.loaded='yes';
                    }catch(e){row.dataset.loaded='';content.textContent=e.name==='AbortError'?'':e.message;}
                });box.append(row);
            }
            if(id){const target=box.querySelector(`[data-report-id="${CSS.escape(id)}"]${version===null?'':`[data-report-version="${version}"]`}`);if(target){target.open=true;target.tabIndex=-1;target.scrollIntoView({block:'start'});target.focus({preventScroll:true});}}
            if(!data.entries.length&&!offset)box.append(E('p','muted','尚无已保存报告。'));
            if(data.next_offset!==null)box.append(button('更多报告',()=>loadMaterialReports(v,{offset:data.next_offset}),'ch-text-button ch-more-reports'));
        }catch(e){if(current(v)&&e.name!=='AbortError')box.replaceChildren(E('p','ch-warning',textError(e)),button('重试读取报告',()=>loadMaterialReports(v,{id,version})));}
    }
    async function adopt(v,sid){
        if(!current(v)||v.adopting||v.busy||v.remoteBusy)return;
        v.adopting=true;paintMessages(v);paintMaterials(v);
        try{
            // Revision alone cannot catch excerpt/source changes. Re-read the
            // server dependency verdict before every user-authorized adoption.
            await refreshMaterials(v);if(!current(v))return;
            const s=v.suggestions.find(x=>x.suggestion_id===sid);
            if(!s || s.applied_item_id || !proposalUsable(v,s)){notice(v,"草案已采纳或依据已变化，请核对研究材料。");return;}
            if(v.material?.teaching){await window.SRA_TEACHING.adopt(v,s);return;}
            const result=await request(path(v,`/suggestions/${encodeURIComponent(sid)}/apply`),{method:"POST",body:{expected_revision:v.material.workspace.revision}});
            if(!current(v))return;v.accepted.add(result.item.item_id);await refreshMaterials(v);notice(v,"已采纳到研究记录，可继续审阅；不表示结论得到验证。");
            if(current(v))window.dispatchEvent(new CustomEvent("sra:records-changed",{detail:{projectId:v.pid}}));
        }catch(e){fail(v,e);if(e.status===409)await refreshMaterials(v).catch(()=>{});}
        finally{v.adopting=false;paintMaterials(v);paintMessages(v);}
    }
    function questionUsable(v,item){
        return !!item && item.status==='active' && !item.needs_review
            && (item.paper_ids || []).every(id=>v.material?.papers?.some(p=>p.paper_id===id));
    }
    function proposalUsable(v,s){
        return s.basis_changed===false && !!s.material_fingerprint
            && (s.related_ids || []).every(id=>questionUsable(v,v.material?.workspace.items.find(i=>i.item_id===id)));
    }
    function recordStatus(item){
        return !item ? '已采纳 · 记录待核对' : item.status!=='active' ? '历史版本 · 已替换或失效'
            : item.needs_review ? '已采纳 · 待复核' : '已采纳';
    }
    const textOriginLabels={
        author_abstract:'作者摘要',source_abstract:'来源提供的摘要',body_opening:'正文开头摘录',
        imported_excerpt:'导入文本摘录',unknown:'已有文本摘录（摘要来源未核实）',
        body_excerpt:'正文片段',stored_excerpt:'已保存片段（来源未核实）',
    };
    function readingLocation(source){
        if(source.part==='abstract'){
            return ['author_abstract','source_abstract'].includes(source.origin)
                ? '本轮提供的摘要 · '+textOriginLabels[source.origin]
                : '本轮提供的'+(textOriginLabels[source.origin] || textOriginLabels.unknown);
        }
        const type=source.origin==='body_excerpt'?'正文片段':textOriginLabels.stored_excerpt;
        const position=source.page ? '第 '+source.page+' 页'
            : Number.isInteger(source.chunk_index) ? '存储片段 '+(source.chunk_index+1)+' · 页码未知' : '页码及精确位置未知';
        return '本轮提供的'+type+' · '+position;
    }
    function companionDialog(v,paper){
        if(!current(v)||v.busy||v.remoteBusy||v.pending)return;
        const dialog=E('dialog','case-dialog ch-reading-dialog');
        dialog.setAttribute('aria-label','带我读这篇');
        dialog.append(E('h3','','带我读这篇'),E('p','',paper.title),
            E('p','muted small','每次选一个阅读目标。选择后只提交本次讲解，也可以关掉窗口，回到对话自由提问。'));
        const goals=[
            ['purpose','研究目的','这篇论文想解决什么问题？为什么值得研究？'],
            ['method','方法步骤','这篇论文的方法怎样工作？请说明输入、关键步骤和输出。'],
            ['evidence','实验与证据','这篇论文的实验怎样比较？结果支持什么、不能说明什么？'],
            ['limitations','局限与我的课题','这篇论文有哪些局限？与当前课题有什么可能的关系？'],
        ];
        for(const [goal,label,question] of goals){
            const choice=button(label,()=>{
                if(!current(v)||v.busy||v.remoteBusy||v.pending)return;
                dialog.close();panel(v,false);
                firstSend(v,question,{standaloneReply:true,readingGuide:{paper_id:paper.paper_id,goal}});
            });
            const hint=E('small','muted',question);hint.id='reading-goal-'+goal;
            choice.setAttribute('aria-describedby',hint.id);
            const row=E('div','ch-reading-choice');row.append(choice,hint);dialog.append(row);
        }
        dialog.append(button('关闭伴读选择',()=>dialog.close(),'ch-text-button'));
        dialog.addEventListener('close',()=>dialog.remove(),{once:true});
        v.root.append(dialog);dialog.showModal();
    }
    function passageLastKey(v){return 'sra.ch.passage-last.'+scope(v.pid,v.cid);}
    async function readingDigest(text){
        const bytes=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(text));
        return Array.from(new Uint8Array(bytes),b=>b.toString(16).padStart(2,'0')).join('');
    }
    function passageSelection(block,whole){
        const raw=block.textContent;
        const points=Array.from(raw);
        if(whole){
            if(!raw.trim())throw new Error('这段没有可处理的原文。');
            if(points.length>1000)throw new Error('这段超过 1000 个字符，请先在段内选取较短的一部分。');
            return {start:0,end:points.length,text:raw};
        }
        const selection=window.getSelection();
        if(!selection?.rangeCount || selection.isCollapsed)throw new Error('请先选中一段原文，或使用「翻译这段」「解释这段」。');
        const range=selection.getRangeAt(0);
        if(!block.contains(range.startContainer) || !block.contains(range.endContainer))
            throw new Error('选段跨越了不同来源。请在同一段原文中重新选择。');
        const prefix=document.createRange();
        prefix.selectNodeContents(block);prefix.setEnd(range.startContainer,range.startOffset);
        const start=Array.from(prefix.toString()).length,text=range.toString(),end=start+Array.from(text).length;
        if(!text.trim())throw new Error('选段为空，请选中要处理的文字。');
        if(end-start>1000)throw new Error('选段超过 1000 个字符，请缩小范围。');
        if(points.slice(start,end).join('')!==text)throw new Error('选段位置无法核对，请完整选中字符后再试。');
        return {start,end,text};
    }
    function paperText(v,text,descriptor){
        const area=E('div','ch-paper-text'),block=E('blockquote','ch-passage-original',text);
        area.append(block);
        if(!descriptor||!v.cid||v.material?.teaching||!/[a-z]{2}/i.test(text))return area;
        const tools=E('div','ch-passage-tools'),status=E('small','ch-passage-error');
        status.setAttribute('role','status');
        const open=(whole,op)=>{
            status.textContent='';
            try{passageDialog(v,{...descriptor,original:text,range:passageSelection(block,whole)},op);}
            catch(e){status.textContent=e.message;}
        };
        const choose=button('处理选中的文字',()=>open(false,null),'ch-text-button');
        choose.addEventListener('pointerdown',e=>e.preventDefault());
        tools.append(choose,button('翻译这段',()=>open(true,'translate'),'ch-text-button'),
            button('解释这段',()=>open(true,'explain'),'ch-text-button'));
        area.append(tools,status);return area;
    }
    function passageDialog(v,source,initialOperation=null,restoreId=null){
        if(!current(v)||!v.cid||(!source&&!restoreId))return;
        v.passageDialog?.close();
        const dialog=E('dialog','case-dialog ch-reading-dialog ch-passage-dialog');
        v.passageDialog=dialog;
        dialog.setAttribute('aria-label','论文选段');
        const heading=E('h3','','论文选段'),status=E('p','muted small'),content=E('div','ch-passage-result');
        const controls=E('div','ch-passage-tools'),actions=E('div','ch-passage-tools');
        status.setAttribute('role','status');
        let rid=restoreId,busy=false,timer=null,sequence=0;
        const active=()=>current(v)&&dialog.open&&v.passageDialog===dialog;
        const reqPath=(suffix='')=>path(v,'/requests/'+encodeURIComponent(rid)+suffix);
        const showOriginal=s=>{
            const position=s.page?' · 第 '+s.page+' 页':s.part==='excerpt'
                ? (Number.isInteger(s.chunk_index)?' · 存储片段 '+(s.chunk_index+1):'')+' · 页码未知':'';
            content.replaceChildren(E('strong','',s.title),E('p','muted small',
                (s.historical?'历史原文快照 · ':'')+(s.scope || '原文预览')+position+' · 仅显示本次选段'),
                E('blockquote','ch-passage-original',s.text));
        };
        const show=view=>{
            if(!active())return;
            actions.replaceChildren();
            controls.querySelectorAll('button').forEach(b=>b.disabled=view.status==='processing');
            if(view.passage?.source)showOriginal(view.passage.source);
            const result=view.passage?.result;
            if(view.status==='processing'){
                status.textContent='正在处理这段原文。关闭窗口后，可用「查看上次选段」核对结果。';
                actions.append(button('取消本次处理',()=>transition('/cancel-passage'),'ch-text-button'));
                timer=setTimeout(check,900);
                return;
            }
            if(view.status==='completed'&&result){
                status.textContent='仅供阅读理解。结果不会写入论文原文、研究结论或正式材料。';
                content.append(E('h4','',result.translation?'中文翻译':'通俗解释'),
                    E('p','ch-passage-original',result.translation||result.explanation));
                if(result.terms.length){
                    const terms=E('ul');for(const term of result.terms)terms.append(E('li','',term));
                    content.append(E('h4','','术语说明'),terms);
                }
                return;
            }
            status.textContent=view.error || '结果尚未确认。可再次核对原请求。';
            actions.append(button('核对原请求',check,'ch-text-button'));
            if(view.failure?.can_retry)actions.append(button('确认重试本次选段',()=>transition('/retry'),'ch-text-button'));
        };
        const unknown=(error,missing=false)=>{
            if(!active())return;
            status.textContent=missing?'尚未查到该选段请求。可核对原编号，或回到原文明确重新提交。':error.message+' 可核对原请求状态。';
            actions.replaceChildren(button('核对原请求',check,'ch-text-button'));
        };
        async function check(){
            clearTimeout(timer);if(!active()||!rid||busy)return;
            const ticket=++sequence;
            try{const view=await request(reqPath(),{signal:v.reads.signal});if(ticket===sequence)show(view);}
            catch(e){if(ticket===sequence)unknown(e,e.status===404);}
        }
        async function transition(suffix){
            if(!active()||busy)return;
            busy=true;sequence++;clearTimeout(timer);
            try{show(await request(reqPath(suffix),{method:'POST',body:suffix==='/retry'?{wait_for_completion:false}:undefined}));}
            catch(e){if(e.data?.request_id===rid)show(e.data);else unknown(e);}
            finally{busy=false;}
        }
        async function submit(operation){
            if(!active()||busy||!source)return;
            busy=true;sequence++;clearTimeout(timer);
            try{
                const passage={operation,paper_id:source.paper_id,source:source.source,message_id:source.message_id||'',
                    locator:source.locator||'',version:source.version||await readingDigest(source.original),...source.range};
                const parts=[passage.paper_id,passage.source,passage.message_id,passage.locator,
                    passage.version,operation,passage.start,passage.end];
                rid='passage-'+await readingDigest(JSON.stringify(parts));
                if(!active())return;
                store.set(passageLastKey(v),rid);
                const last=v.r.materialBody.querySelector('.ch-passage-last');if(last)last.disabled=false;
                try{show(await request(reqPath(),{signal:v.reads.signal}));return;}
                catch(e){if(e.status!==404)throw e;}
                if(!active())return;
                status.textContent='正在提交本次选段…';actions.replaceChildren();
                show(await request(path(v,'/messages'),{method:'POST',body:{request_id:rid,content:'论文选段',passage,wait_for_completion:false}}));
            }catch(e){if(e.data?.request_id===rid)show(e.data);else unknown(e);}
            finally{busy=false;}
        }
        if(source){
            showOriginal({...source,text:source.range.text});
            status.textContent='选择翻译或解释后，提交一次处理。';
            controls.append(button('翻译成中文',()=>submit('translate')),button('用通俗的话解释',()=>submit('explain')));
        }
        dialog.append(heading,button('关闭选段窗口',()=>dialog.close(),'ch-text-button'),status,content,controls,actions);
        dialog.addEventListener('close',()=>{clearTimeout(timer);dialog.remove();},{once:true});
        v.root.append(dialog);dialog.showModal();
        if(restoreId)check();else if(initialOperation)submit(initialOperation);
    }
    function sourceBlock(v,source,{stale=false,historical=false,binding=null}={}){
        const row=E('div','ch-gap-source');
        const descriptor=binding && !historical ? {...binding,paper_id:source.paper_id,title:source.title,scope:readingLocation(source),historical:true} : null;
        row.append(E('strong','',source.title),E('small','',readingLocation(source)),paperText(v,source.quote,descriptor));
        if(!historical && v.material?.papers?.some(p=>p.paper_id===source.paper_id)){
            const label=stale?'查看当前资料':'查看来源';
            const open=button(label,()=>openMaterial(v,'papers',source.paper_id,null,{...source,historical:stale,binding:descriptor}),'ch-citation');
            open.setAttribute('aria-label',label+'：'+source.title);row.append(open);
        }else row.append(E('small','muted','当前项目无法定位此来源，保留当时的引文。'));
        return row;
    }
    function paperReadingDetails(v,m){
        const stale=m.reading_basis_changed!==false;
        const detail=E('details','ch-paper-reading ch-gap-detail');detail.dataset.gapKey=m.message_id+':paper-reading';
        detail.append(E('summary','',`本轮论文依据 · ${m.reading_materials.length} 篇`),
            E('p','muted small','下列是生成时提供的内容，未覆盖全文。引文已与当时提供的文本核对。'));
        if(stale)detail.append(E('p','ch-warning','资料或项目记录已更新。以下保留回答生成时的范围和原文。'));
        for(const paper of m.reading_materials){
            const section=E('section','ch-reading-paper');section.dataset.readingPaper=paper.paper_id;
            section.append(E('strong','',paper.title),E('p','muted small',paper.scope));
            if(paper.selection_note)section.append(E('p','muted small',paper.selection_note));
            for(const [index,cite] of (m.reading_citations||[]).entries()){
                if(cite.paper_id!==paper.paper_id)continue;
                const block=sourceBlock(v,cite,{stale,historical:m.historical_project_context,
                    binding:{source:'citation',message_id:m.message_id,locator:String(index),pdf_version:paper.pdf_version}});
                block.dataset.citationIndex=String(index);
                block.tabIndex=-1;
                section.append(block);
            }
            if(paper.abstract || paper.excerpts.length){
                const text=E('details','ch-gap-detail');text.dataset.gapKey=m.message_id+':input:'+paper.paper_id;
                text.append(E('summary','','展开本轮提供的原文'));
                if(paper.abstract)text.append(sourceBlock(v,{
                    paper_id:paper.paper_id,title:paper.title,part:'abstract',origin:paper.preview_origin,quote:paper.abstract,
                },{stale,historical:m.historical_project_context,binding:{source:'abstract',message_id:m.message_id}}));
                for(const excerpt of paper.excerpts)text.append(sourceBlock(v,{
                    ...excerpt,paper_id:paper.paper_id,title:paper.title,part:'excerpt',quote:excerpt.text,
                },{stale,historical:m.historical_project_context,
                    binding:{source:'excerpt',message_id:m.message_id,locator:excerpt.excerpt_id}}));
                section.append(text);
            }else if(!m.historical_project_context && v.material?.papers?.some(p=>p.paper_id===paper.paper_id)){
                section.append(button('查看论文资料',()=>openMaterial(v,'papers',paper.paper_id),'ch-citation'));
            }
            detail.append(section);
        }
        return detail;
    }
    function bindComparisonSources(v,card,m){
        const reply=card.querySelector('.ch-rich'),detail=card.querySelector('.ch-paper-reading');
        if(!reply || !detail)return;
        const walker=document.createTreeWalker(reply,NodeFilter.SHOW_TEXT),nodes=[];
        while(walker.nextNode())nodes.push(walker.currentNode);
        for(const node of nodes){
            const pattern=/\[原文 (\d+)\]/g;
            const parts=document.createDocumentFragment();
            let offset=0;
            for(const match of node.data.matchAll(pattern)){
                const index=Number(match[1])-1,citation=m.reading_citations?.[index];
                const target=detail.querySelector(`[data-citation-index="${index}"]`);
                if(!citation || !target)continue;
                parts.append(node.data.slice(offset,match.index));
                const link=button('原文 '+match[1]+(citation.page?' · 第 '+citation.page+' 页':''),()=>{
                    const paper=m.reading_materials.find(p=>p.paper_id===citation.paper_id);
                    if(citation.page && !m.historical_project_context && paper?.pdf_version){
                        openOriginal(v,citation.paper_id,{...citation,pdf_version:paper.pdf_version});
                        return;
                    }
                    detail.open=true;
                    target.focus({preventScroll:true});
                    target.scrollIntoView({block:'nearest'});
                },'ch-citation');
                link.setAttribute('aria-label',`原文 ${match[1]}：${citation.title}${citation.page?'，第 '+citation.page+' 页':''}`);
                link.dataset.comparisonSource=String(index);
                parts.append(link);
                offset=match.index+match[0].length;
            }
            if(offset){parts.append(node.data.slice(offset));node.replaceWith(parts);}
        }
    }
    function gapEvidence(v,gap,{key,link=null,stale=false,historical=false,messageId=null,gapIndex=null}){
        const box=E('section','ch-gap-evidence');
        box.append(E('small','ch-gap-kind',({
            stated_limitation:'文献明确提到的局限',
            comparison:'比较材料得到的可能不足',
            hypothesis:'尚待验证的研究设想',
        })[gap.kind]),E('p','ch-gap-summary',gap.summary));
        if(link)box.append(E('p','','问题从这里来：'+link.connection));
        if(gap.reading_note)box.append(E('p','muted small',gap.reading_note));
        if(stale)box.append(E('p','ch-warning','项目材料或记录已更新。以下是生成时的说明，请结合当前资料核对。'));
        const detail=E('details','ch-gap-detail');detail.dataset.gapKey=key;
        detail.append(E('summary','','展开依据与待核查事项'));
        if(gap.existing_work)detail.append(E('p','','已有研究：'+gap.existing_work));
        detail.append(E('p','','为什么值得核查：'+gap.why),E('p','','仍不确定：'+gap.uncertainty));
        if(link)detail.append(E('p','','可能的价值：'+link.value),E('p','','需要的资料或条件：'+link.requirements),E('p','','候选仍待确认：'+link.uncertainty));
        if(!gap.sources.length)detail.append(E('p','muted small','本轮没有可用于支撑这一设想的内容引文。'));
        for(const [index,source] of gap.sources.entries())detail.append(sourceBlock(v,source,{stale,historical,
            binding:messageId ? {source:'gap',message_id:messageId,locator:gapIndex+':'+index} : null}));
        box.append(detail);return box;
    }
    function questionCard(v,s,{material=false,currentQuestion=false,primary=false}={}){
        const proposal=!!s.suggestion_id,item=proposal ? v.material?.workspace.items.find(i=>i.item_id===s.applied_item_id) : s;
        const draft=proposal && !s.applied_item_id,stale=draft && !proposalUsable(v,s);
        const card=E('section','ch-proposal-preview ch-question-card');
        if(proposal)card.dataset.questionSuggestion=s.suggestion_id;
        if(item)card.dataset.questionRecord=item.item_id;
        const status=draft ? stale?'候选问题 · 依据待复核':'候选问题 · 尚未确认' : recordStatus(item).replace(/^已采纳/,'已确认');
        card.append(E('strong','',s.title),E('p','ch-record-status',status+(currentQuestion?' · 当前问题':'')));
        const basis=s.gap_snapshot ? s : item && v.suggestions.find(p=>p.applied_item_id===item.item_id && p.gap_snapshot);
        if(basis){
            const origin=v.messages.find(message=>message.suggestion_ids?.includes(basis.suggestion_id));
            card.append(gapEvidence(v,basis.gap_snapshot,{key:basis.suggestion_id,link:basis.gap_link,stale:basis.basis_changed!==false,
                messageId:origin?.message_id,gapIndex:basis.gap_link?.gap_index}));
        }
        if(material)card.append(rich(visibleContent(v,(item || s).content)));
        else if(draft){
            const body=E('details','ch-question-detail');body.append(E('summary','','查看候选内容'),rich(visibleContent(v,s.content)));card.append(body);
        }
        if(!material && !draft && item)card.append(button('查看这个问题',()=>openMaterial(v,'question',item.item_id),'ch-text-button'));
        if(!v.material?.teaching && (draft || questionUsable(v,item))){
            card.append(button('讨论或修改这个问题',()=>{if(material)panel(v,false);preparePlanInput(v,`请讨论这个研究问题「${s.title}」：`,null);},'ch-text-button'));
        }
        if(draft && !stale){
            const b=button('确认这个研究问题',()=>adopt(v,s.suggestion_id),primary?'btn ch-card-primary':'btn btn-secondary');
            b.disabled=v.adopting||v.busy||v.remoteBusy;
            if(v.material?.teaching)b.dataset.caseOption='adopt_question';
            b.append(E('small','ch-option-expectation','将这条候选保存为正式研究问题。'));card.append(b);
        }
        const alreadyInChat=material && v.messages.some(m=>m.suggestion_ids?.some(id=>v.suggestions.some(candidate=>candidate.suggestion_id===id&&candidate.applied_item_id===item?.item_id)));
        if(!draft && !alreadyInChat && questionUsable(v,item) && !v.material?.teaching && g.cap?.research_plan_templates && v.material.research_scope?.supported!==false){
            const b=button('准备方法草案请求',()=>{
                if(!current(v)||!questionUsable(v,v.material.workspace.items.find(i=>i.item_id===item.item_id)))return;
                if(material)panel(v,false,{restore:false});
                v.planOrigin=material?v.r.panelToggle:b;
                v.r.planQuestion.value=item.item_id;v.r.planQuestion.onchange?.();
                v.r.planTools.hidden=false;v.r.planTools.open=true;v.r.planMethod.focus();
            },'btn btn-secondary');
            b.append(E('small','ch-option-expectation','核对问题和方法，填好请求后由你发送。'));card.append(b);
        }
        return card;
    }
    function latestSearch(v){
        const m=v.messages.at(-1);
        return m?.role==='assistant' && !m.historical_project_context && (m.actions || []).find(a=>a.type==='start_search' && a.enabled!==false);
    }
    function searchButton(v,search,run){
        const b=button('补充文献'+(search.topic?'：'+search.topic:''),()=>run(b),'btn btn-secondary ch-action-card');
        b.dataset.actionType='start_search';b.disabled=v.actionBusy||v.busy||v.remoteBusy;
        b.append(E('small','ch-option-expectation','先核对检索范围，确认后才开始检索，可能产生费用。'));
        return b;
    }
    function closePlanTools(v){
        v.r.planTools.open=false;
        const target=v.planOrigin?.isConnected ? v.planOrigin : v.r.panelToggle;
        target.focus({preventScroll:true});
    }
    function planReview(v,item,draft){
        if(draft && item.applied_item_id){const saved=v.material?.workspace.items.find(i=>i.item_id===item.applied_item_id);if(saved)return planReview(v,saved,false);}
        const names={computational:"计算研究",theoretical:"理论研究",experimental:"实验研究设计"},box=E("details","ch-plan-review");box.dataset.planId=item.item_id || item.suggestion_id;
        const stale=draft ? !proposalUsable(v,item) : item.needs_review;
        box.append(E("summary","",`${draft ? item.applied_item_id ? "已采纳草案" : "未采纳讨论稿" : "已保存方案"} · ${names[item.plan?.method] || "历史未标类型"} · ${item.plan_version!=null ? 'v'+item.plan_version : draft ? '尚无正式版本' : '历史未标版'}${stale ? ' · 待复核' : ''}`));
        const q=v.material?.workspace.items.find(i=>i.item_id===item.plan?.question_id || i.kind==="question" && item.related_ids?.includes(i.item_id)),old=v.material?.workspace.items.find(i=>i.item_id===item.supersedes_id);
        box.append(E("p","muted small",`关联问题：${q?.title || '需核对'}${old ? '；修订自：'+old.title+(old.plan_version!=null ? '（v'+old.plan_version+'）' : '') : ''}`));
        if(old?.plan && item.plan){const changes=E('div','ch-plan-change');changes.append(E('strong','','本次修订变化'));
            let count=0;for(const [key,label] of [['objective','研究目标'],['conditions','资料条件'],['method','技术路线'],['validation','验证设计'],['feasibility','资源与可行性']]){const a=old.plan.sections.find(s=>s.key===key)?.statements.map(s=>s.text).join('；'),b=item.plan.sections.find(s=>s.key===key)?.statements.map(s=>s.text).join('；');if(a!==b){changes.append(E('p','',label+'：'+(a||'旧版未提供').slice(0,110)+' → '+(b||'新版未提供').slice(0,140)));count++;}}
            for(const key of ['resources','time_budget','budget','data_access'])if(JSON.stringify(old.plan.conditions[key])!==JSON.stringify(item.plan.conditions[key])){changes.append(E('p','',({resources:'资源',time_budget:'时间',budget:'预算',data_access:'数据权限'})[key]+'条件：'+old.plan.conditions[key].value+' → '+item.plan.conditions[key].value));count++;}
            if(!count)changes.append(E('p','','上述目标、条件与验证设计未检测到文字变化；请结合完整正文审阅，不能仅凭版本号认定有实质改进。'));box.append(changes);}else if(old){const changes=E('div','ch-plan-change');changes.append(E('strong','','本次修订变化'),E('p','','旧版缺少结构化方案，无法可靠自动比较具体变化；请对照旧版正文审阅，不仅依据版本号。'));box.append(changes);}
        // Presentation only: keep saved bodies/exports immutable. Collapse only
        // exact renderer boilerplate, never specific evidence gaps or conditions.
        let body=item.content || "";
        if(item.plan){
            body=body.replace(/^\*\*方案类型：[^\n]+ · 模板 [^\n]+\*\*\s*$/m,"")
                .replace(/^> 研究方案建议，尚未执行。结构完整不等于科学有效；采纳状态见记录标记。\s*$/m,"");
            if(v.material?.teaching)body=body.replace(/^教学案例，使用预先整理的资料；不是实时检索或实验结果。\s*$/m,"");
            const pending="## 待讨论事项\n\n"+item.plan.unconfirmed.map(s=>"- "+s).join("\n\n");
            if(item.plan.unconfirmed.length)body=body.replace(pending,"");
        }
        box.append(E("p","muted small",v.material?.teaching ? "教学方案 · 预置资料，未执行。结构与依据检查仅供讨论。" : "结构与依据检查仅供讨论；历史版本可能按较早规则生成，读取时不会重验或改写原正文。方案尚未执行，结论未验证。"),rich(visibleContent(v,body)));
        if(item.plan?.evidence_layout==='appendix-v1'){
            const sources=new Map();
            for(const section of item.plan.sections)for(const statement of section.statements){
                if(statement.evidence_id && statement.paper_origin && !sources.has(statement.evidence_id))sources.set(statement.evidence_id,statement);
            }
            if(sources.size){
                const details=E('details','ch-plan-evidence');details.append(E('summary','','展开文献原文快照'));
                for(const [index,statement] of [...sources.values()].entries()){
                    const source=statement.paper_origin, page=source.page==null?'':' · 第 '+source.page+' 页';
                    const quote=E('blockquote','ch-plan-source-quote',statement.quote);
                    details.append(E('p','muted small','证据 '+(index+1)+' · '+source.title+page),quote);
                }
                box.append(details);
            }
        }
        if(item.plan?.unconfirmed.length)box.append(E("p","ch-warning","待确认／待讨论："+item.plan.unconfirmed.join("；")));
        const metadata=E("details","ch-plan-metadata");metadata.append(E("summary","","版本与技术详情"),E("p","muted small",`模板：${item.plan?.template_version || '旧结构'}；记录：${item.item_id || item.suggestion_id}；问题记录：${q?.item_id || '需核对'}；修订记录：${item.plan?.revised_from_draft_id || item.supersedes_id || '无'}`));box.append(metadata);
        const controls=E("div","ch-plan-controls");
        if(v.material?.teaching){
            controls.append(button("修改条件",()=>window.SRA_TEACHING.revise(v)),button("讨论某一部分",()=>{panel(v,false);preparePlanInput(v,"这个方案需要什么条件？",null);}));
            if(draft && !item.applied_item_id){const b=button(stale ? "依据待复核，不能直接采纳" : "保存当前方案",()=>adopt(v,item.suggestion_id));b.dataset.caseOption="adopt_plan";b.disabled=stale || v.adopting;controls.append(b);}
        }
        else {
        controls.append(button("讨论某一部分",()=>{panel(v,false);preparePlanInput(v,`请讨论${item.title}的某一部分（请填写章节）：`,null);}));
        const available=!stale && questionUsable(v,q) && (draft ? !item.applied_item_id : item.status==='active');
        if(available && !draft && v.material?.workflow?.flow?.plan?.item_id!==item.item_id)controls.append(button("设为当前方案",async()=>{try{await request(`/api/projects/${encodeURIComponent(v.pid)}/workspace/focus`,{method:"PUT",body:{expected_revision:v.material.workspace.revision,focus:{question:q.item_id,plan:item.item_id}}});await refreshMaterials(v);}catch(e){fail(v,e);}}));
        if(available)controls.append(button(draft?'修改草案':'请求修订方案',()=>{panel(v,false);preparePlanInput(v,`请修订方案「${item.title}」，修改要求：`,{method:item.plan?.method || null,question_id:q.item_id,supersedes_id:draft ? item.supersedes_id || null : item.item_id,...(draft ? {revises_suggestion_id:item.suggestion_id} : {})});}));
        if(draft && available){const b=button('采纳为正式方案',()=>adopt(v,item.suggestion_id),'btn ch-card-primary');b.disabled=v.adopting||v.busy||v.remoteBusy;controls.append(b);}
        if(!available)controls.append(E('p','ch-warning',draft?'草案依据待核对，保留原稿供查看。':recordStatus(item)));
        }
        const link=E("a","btn btn-secondary","下载此版本（MD）");link.href=BASE+`/api/projects/${encodeURIComponent(v.pid)}`+(draft ? `/conversations/${encodeURIComponent(v.cid)}/suggestions/${encodeURIComponent(item.suggestion_id)}/export` : `/exports/items/${encodeURIComponent(item.item_id)}`);link.setAttribute("download","");controls.append(link);box.append(controls);return box;
    }
    function planPreview(v,s){const p=E('section','ch-proposal-preview');p.dataset.planPreviewId=s.suggestion_id;
        const item=v.material?.workspace.items.find(i=>i.item_id===s.applied_item_id);
        p.append(E('strong','',s.title),E('p','ch-record-status',s.applied_item_id?'方案 · '+recordStatus(item):proposalUsable(v,s)?'方案草案 · 待审阅':'方案草案 · 依据待复核'));
        const list=E('ul','ch-plan-preview-list');for(const [key,label] of [['objective','要研究什么'],['method','准备怎么研究'],['validation','如何判断'],['conditions','需要的条件']]){const text=s.plan.sections.find(sec=>sec.key===key)?.statements.map(st=>st.text).join('；') || '尚待确认';const n=E('li','',label+'：'+text.slice(0,110)+(text.length>110?'…':''));n.title=text;list.append(n);}list.append(E('li','','待确认：'+s.plan.unconfirmed.slice(0,2).join('；')));p.append(list);
        if(!s.applied_item_id && (s.basis_changed!==false || !s.material_fingerprint))p.append(E('p','ch-warning','依据待复核；可查看原草案，不能直接采纳。'));
        p.append(button('打开方案',()=>openMaterial(v,'proposal',s.suggestion_id)));return p;}
    function preparePlanInput(v,text,request){
        if(!current(v))return;
        if(v.planRequest && !request){notice(v,'输入区已有方案请求。请先发送，或取消方案设置并核对文字后再添加讨论提纲。');return;}
        if((v.r.input.value.trim() || v.planRequest) && !window.confirm(request ? "是否保留已有文字、追加这段要求，并使用本次选定的方案设置？" : "输入框已有草稿，是否保留并追加这段讨论提纲？"))return;
        v.r.input.value=v.r.input.value.trim() ? v.r.input.value+"\n\n"+text : text;
        if(request){v.planRequest=request;v.r.planMethod.value=request.method || "";v.r.planQuestion.value=request.question_id || "";}
        v.r.planTools.open=false;v.r.input.dispatchEvent(new Event('input'));paintHeader(v);v.r.input.focus();
    }
    async function chooseReply(v,message,option){
        if(!current(v) || v.busy || v.remoteBusy || v.optionSending)return;
        v.optionSending=true;paintMessages(v);
        try{
            if(v.pending){notice(v,'请先核对原待处理请求。当前输入与附件已保留。');return;}
            if(hasUnsent(v.pid,v.cid)){
                const dialog=E("dialog","ch-reply-confirm");dialog.setAttribute("aria-label","保留未发送草稿");dialog.append(E("h3","","保留当前草稿和附件"),E("p","","本次只发送："+option.content),E("p","","当前文字、附件与待发送的方案要求留在输入区。"));
                const use=await new Promise(resolve=>{const done=value=>{dialog.close();dialog.remove();resolve(value);};dialog.append(button("保留草稿，暂不发送",()=>done(false)),button("保留草稿并发送推荐",()=>done(true)));dialog.addEventListener("cancel",e=>{e.preventDefault();done(false);},{once:true});v.root.append(dialog);dialog.showModal();dialog.querySelector('button').focus();});
                if(!use || !current(v))return;
            }
            if(current(v))await firstSend(v,option.content,{standaloneReply:true});
        }finally{v.optionSending=false;if(current(v)){paintMessages(v);v.r.input.focus();}}
    }
    async function runSearchAction(v,message,action,origin){
        if(!current(v) || v.actionBusy || latestSearch(v)!==action)return;v.actionBusy=true;
        try{const result=await request(path(v,`/messages/${encodeURIComponent(message.message_id)}/actions/${encodeURIComponent(action.action_id)}`),{method:"POST",body:{expected_revision:v.material?.workspace.revision}});if(!current(v))return;
            if(result.type==="start_search" && latestSearch(v)?.action_id===action.action_id)startFromCard(v,message,action,origin);
        }catch(e){if(current(v)){fail(v,e);if(e.status===409)await refreshMaterials(v).catch(()=>{});}}
        finally{v.actionBusy=false;}
    }
    async function settings(v,quiet=false){
        if(!current(v)||!v.cid||!v.meta||v.settingsSaving)return;
        const choice=v.pendingDiscussion;
        const values=readSettings(v);
        // Only an explicit unsaved choice may change the server's step.
        if(choice)values.discussion_step=choice.step;
        else delete values.discussion_step;
        if(!choice && Object.keys(values).every(k=>values[k]===v.meta[k]))return;
        v.settingsSaving=true;paintHeader(v);
        try{
            const data=await request(path(v),{method:"PATCH",body:values});
            if(!current(v))return;
            v.meta=data.conversation;
            v.discussionStep=v.meta.discussion_step || null;
            if(choice && v.discussionStep!==choice.step)throw new Error('讨论起点尚未确认保存，请核对后再发送。');
            settleDiscussionDraft(v,choice);
            if(!quiet && !v.pendingDiscussion)notice(v,"讨论设置已保存，不改变项目研究进度。");
        }finally{
            v.settingsSaving=false;
            paintHeader(v);
        }
    }
    function pendingSave(v){if(v.pending)store.set(pendingKey(v),v.pending);}
    function clearPending(v,rid){if(v.pending?.body.request_id===rid){v.pending=null;store.remove(pendingKey(v));}}
    function applyResponse(v,result){
        v.requests[result.request_id]={status:result.status,error:result.error,callAudit:result.call_audit,failure:result.failure,recovery_request_id:result.recovery_request_id,recovery_of:result.recovery_of};
        if(result.recovery_of)v.requests[result.recovery_of]={...v.requests[result.recovery_of],recovery_request_id:result.request_id};
        merge(v,result.messages || []);
        if(result.status==="completed" || result.status==="failed" || result.status==="interrupted"){
            clearPending(v,result.request_id);
            if(v.waitingNotice===result.request_id){notice(v,"");v.waitingNotice=null;}
        }
        v.remoteBusy=Object.values(v.requests).some(r=>r.status==="processing");paintMessages(v);paintHeader(v);
    }
    function schedule(v){
        if(!current(v))return;clearTimeout(v.timer);
        v.timer=setTimeout(async()=>{
            if(!current(v))return;
            for(const [rid,r] of Object.entries(v.requests))if(["processing","unknown"].includes(r.status))await checkRequest(v,rid,true);
            if(current(v) && !v.r.panel.hidden)await refreshMaterials(v).catch(e=>{if(e.name!=="AbortError")fail(v,e);});
            schedule(v);
        },2500);
    }
    function composerMatches(v,body){
        return v.r.input.value.trim()===body.content && !attachment(v) && !v.planRequest
            && (v.selectedItemId || null)===(body.selected_item_id || null)
            && JSON.stringify(v.paperIds)===JSON.stringify(body.selected_paper_ids || []);
    }
    function clearAcceptedInput(v,body,version){
        if(current(v) && v.inputVersion===version && composerMatches(v,body)){
            v.r.input.value='';v.inputVersion++;saveDraft(v);
        }
    }
    async function originalState(v,rid){
        try{return {chat:await request(path(v,`/requests/${encodeURIComponent(rid)}`),{signal:v.reads.signal})};}
        catch(e){if(e.status!==404 || !String(e.message).includes('消息请求'))throw e;}
        // Explicit search messages live in the existing task table, not the chat
        // request table. Absence must be established there too before rebasing.
        if(g.cap?.research_search){
            let offset=0;
            for(let page=0;page<10;page++){
                const rows=await request(path(v,`/research-tasks?limit=100&offset=${offset}`),{signal:v.reads.signal});
                const task=rows.tasks.find(t=>t.request_id===rid);
                if(task)return {task};
                if(rows.next_offset==null)return null;
                offset=rows.next_offset;
            }
            throw new Error('原检索历史较多，尚未完成请求核对。请查看任务记录；未修改原请求或重新提交。');
        }
        return null;
    }
    async function checkRequest(v,rid,quiet=false){
        if(!v.cid)return;
        try{
            const known=await originalState(v,rid);if(!current(v))return;
            if(!known){
                v.requests[rid]={status:'not_submitted',error:v.pending?.needs_review?'研究材料已有更新，请核对依据后用原请求继续；原输入与编号保留。':'尚未查到原请求。请核对后主动用原请求提交，不会自动重发。'};
                v.remoteBusy=Object.values(v.requests).some(r=>r.status==='processing');paintMessages(v);paintHeader(v);return null;
            }
            if(known.task){v.requests[rid]={status:'completed'};clearPending(v,rid);registerTask(v,known.task);return known;}
            const data=known.chat;
            v.deliveryBusy=data.status==='completed';applyResponse(v,data);
            if(data.recovery_request_id && !v.requests[data.recovery_request_id]?.status)await checkRequest(v,data.recovery_request_id,true);
            try{if(data.status==='completed'){await newMessages(v);await refreshMaterials(v);}}
            finally{v.deliveryBusy=false;if(current(v))paintHeader(v);}
            return known;
        }catch(e){
            if(!current(v) || e.name==='AbortError')return;
            if(e.data?.detail?.code==='conversation_moved'){v.requests[rid]={status:'moved',error:e.message};fail(v,e);return;}
            if(e.status===404){v.writable=false;v.requests[rid]={status:'unavailable',error:textError(e)};}
            if(!quiet || e.status===404)fail(v,e);
            return undefined; // Unconfirmed is never permission to rebase/resubmit.
        }
    }
    async function reviewPending(v,pending){
        await refreshMaterials(v);if(!current(v)||v.pending!==pending)return false;
        const revision=v.material.workspace.revision,brief=v.material.workspace.brief || {};
        const confirmed=await new Promise(resolve=>{
            const dialog=E('dialog','case-dialog');dialog.setAttribute('aria-label','核对更新后的研究依据');
            const finish=value=>{dialog.close();dialog.remove();resolve(value);};
            dialog.append(E('h3','','核对更新后的研究依据'),E('p','',`原请求使用版本 ${pending.body.expected_revision}，当前是版本 ${revision}。请核对当前条件和原引用，再决定是否继续。`));
            dialog.append(E('p','small','原请求：'+pending.body.content));
            for(const id of pending.body.selected_paper_ids || [])dialog.append(E('p','small','原引用资料：'+(v.material.papers.find(p=>p.paper_id===id)?.title || id)));
            if(pending.body.selected_item_id)dialog.append(E('p','small','原采纳目标：'+(v.material.workspace.items.find(i=>i.item_id===pending.body.selected_item_id)?.title || pending.body.selected_item_id)));
            for(const [key,label] of Object.entries({goal:'研究目标',question:'研究问题',resources:'资源／设备',time_budget:'期限',constraints:'限制条件'})){
                if(brief[key])dialog.append(E('p','small',label+'：'+brief[key]));
            }
            dialog.append(E('p','small','继续只提交原内容及原附件／目标，不会提交等待期间的新编辑。可能调用模型；正式问题与方案仍须明确采纳。'),
                button('确认已核对，继续原请求',()=>finish(true),'btn'),button('返回核对，暂不提交',()=>finish(false)));
            dialog.addEventListener('cancel',e=>{e.preventDefault();finish(false);},{once:true});v.root.append(dialog);dialog.showModal();
        });
        if(!confirmed||!current(v)||v.pending!==pending)return false;
        const known=await checkRequest(v,pending.body.request_id,true);
        if(known!==null||!current(v)||v.pending!==pending){if(current(v))notice(v,'原请求已接受或状态尚未确认，未修改请求依据；请先核对原状态。');return false;}
        const latest=await request(`/api/projects/${encodeURIComponent(v.pid)}/workspace?include_chat=false`,{signal:v.reads.signal});
        if(!current(v)||v.pending!==pending)return false;
        if(latest.workspace.revision!==revision){notice(v,'核对期间研究材料再次变化，请重新核对后继续；原输入与编号保留。');return false;}
        pending.body={...pending.body,expected_revision:revision};pending.needs_review=false;pendingSave(v);
        return true;
    }
    async function resumePending(v,{requireSameInput=false,composeVersion=v.inputVersion}={}){
        if(v.busy||v.remoteBusy||!v.pending)return;
        const pending=v.pending;v.busy=true;paintHeader(v);
        if(pending.standaloneReply)composeVersion=null;
        try{
            const known=await checkRequest(v,pending.body.request_id,true);
            if(!current(v)||v.pending!==pending){if(known)clearAcceptedInput(v,pending.body,composeVersion);return;}
            if(known!==null){if(known)clearAcceptedInput(v,pending.body,composeVersion);notice(v,known?'原请求已由服务端接受，已核对原状态，未重复发送。':'原请求状态尚未确认，请先查询；未修改内容或开启新轮次。');return;}
            if(requireSameInput && !composerMatches(v,pending.body)){
                notice(v,'当前文字、附件或采纳目标与原请求不同。请先用“用原请求重新提交”核对原内容；当前新编辑保留，之后可单独发送。');return;
            }
            if(pending.needs_review && !await reviewPending(v,pending))return;
            if(!current(v)||v.pending!==pending)return;
            await postMessage(v,pending.body,false,composeVersion);
        }catch(e){if(current(v))fail(v,e);}
        finally{v.busy=false;if(current(v))paintHeader(v);}
    }
    async function postMessage(v,body,retry=false,composeVersion=v.inputVersion){
        v.busy=true;v.requests[body.request_id]={status:"processing"};v.remoteBusy=true;paintHeader(v);paintMessages(v);schedule(v);
        try{
            const url=retry ? path(v,`/requests/${encodeURIComponent(body.request_id)}/retry`) : path(v,"/messages");
            // Do NOT attach navigation's read AbortSignal to a generation POST.
            const delivery=g.cap?.background_plan ? {wait_for_completion:false} : {};
            const result=await request(url,{method:"POST",body:retry ? delivery : {...body,...delivery}});
            clearAcceptedInput(v,body,composeVersion);
            if(current(v)){applyResponse(v,result);if(result.status==="completed"){await newMessages(v);await refreshMaterials(v);}}
            if(result.status==="search_started"){
                // 检索任务已接受：用户消息由任务服务持久化，轮询由任务卡片接管。
                v.requests[body.request_id]={status:"completed"};
                clearPending(v,body.request_id);
                if(current(v) && result.task)registerTask(v,result.task);
            }
            if(result.status==="completed" || result.status==="failed")clearPending(v,body.request_id);
        }catch(e){
            if(e.data?.detail?.code==='conversation_moved'){
                if(current(v)){v.requests[body.request_id]={status:'moved',error:e.message};saveDraft(v);fail(v,e);}return;
            }
            if(e.data?.detail?.code==='paper_reading_target'){
                // This rejection precedes request creation. Keep the composer
                // editable so the user can fix the target and send again.
                clearPending(v,body.request_id);
                delete v.requests[body.request_id];
                v.messages=v.messages.filter(m=>!m.optimistic || m.request_id!==body.request_id);
                v.remoteBusy=Object.values(v.requests).some(r=>r.status==='processing');
                if(current(v)){
                    if(v.inputVersion===composeVersion && !v.planRequest && body.plan_request)v.planRequest=body.plan_request;
                    saveDraft(v);fail(v,e);
                }
                return;
            }
            if(e.status===429 && ['account_busy','system_busy'].includes(e.data?.reason_code)){
                if(current(v)){
                    v.requests[body.request_id]={status:'not_submitted',error:e.message};
                    v.remoteBusy=Object.values(v.requests).some(r=>r.status==='processing');
                    if(v.pending?.body.request_id===body.request_id){v.pending.capacity_rejected=true;pendingSave(v);}
                    saveDraft(v);fail(v,e);
                }
                return;
            }
            if(e.data?.request_id){clearAcceptedInput(v,body,composeVersion);if(current(v))applyResponse(v,e.data);if(["failed","interrupted","completed"].includes(e.data.status))clearPending(v,body.request_id);}
            else if(current(v)){
                v.requests[body.request_id]={status:"unknown",error:e.status===409 ? e.message : "响应未确认，正在查询原请求；切换页面不会取消服务端生成。"};
                const known=await checkRequest(v,body.request_id,true);
                if(known)clearAcceptedInput(v,body,composeVersion);
                if(known===null && e.status===409 && v.pending?.body.request_id===body.request_id){
                    v.pending.needs_review=true;pendingSave(v);
                    await refreshMaterials(v).catch(()=>{});
                    if(current(v) && v.pending?.body.request_id===body.request_id){
                        e=new Error('研究材料版本已变化，请核对当前依据，再用原请求继续。原文字、附件关联与请求编号保留。');
                        v.requests[body.request_id].error=e.message;
                    }
                }
            }
            if(current(v)){
                const status=v.requests[body.request_id]?.status;
                if(!e.data?.request_id && status==="completed")notice(v,"已按原请求核对：回复已保存，未重复提交。");
                else if(!e.data?.request_id && status==="processing"){v.waitingNotice=body.request_id;notice(v,"响应暂未返回，原请求仍在处理中；可切换会话，不会自动重发。");}
                else fail(v,e.name==="AbortError" ? new Error("等待响应超时。已查询原 request_id，不会自动换编号重发。") : e);
                if(e.status===409)await refreshMaterials(v).catch(()=>{});
            }
        }finally{v.busy=false;if(current(v)){paintHeader(v);paintMessages(v);conversations(v.pid);recentConversations();projects();schedule(v);}}
    }
    function fileKey(v){return 'sra.ch.file.'+scope(v.pid,v.cid);}
    function attachment(v,{requireFile=false}={}){
        const memory=g.files.get(scope(v.pid,v.cid));let state=store.get(fileKey(v));
        // The actual selected File owns an immutable selection identity. Repair a
        // missing local manifest from that same in-memory selection, never treat
        // it as "no attachment" and silently deliver a text-only request.
        if(!state && memory){state={...memory.state};store.set(fileKey(v),state);}
        if(!state && !memory)return null;
        if(memory && (!state.selection_id || state.selection_id!==memory.selection_id || state.name!==memory.file.name))throw new Error('附件选择状态不一致，尚未上传或发送。请重新选择文件，或明确移除附件；文字已保留。');
        if(requireFile && !memory)throw new Error('请重新选择待上传文件，再继续原项目；不会重新创建项目。');
        return {state:{...state},memory};
    }
    function paintFile(v){
        if(!current(v)||!v.r.filePending)return;
        v.r.filePending.replaceChildren();let selected;
        try{selected=attachment(v);}catch(e){v.r.filePending.append(E('span','ch-warning',e.message));}
        if(!selected && !g.files.has(scope(v.pid,v.cid)) && !store.get(fileKey(v)))return;
        if(selected)v.r.filePending.append(E('span','small',selected.memory?'待提交资料：'+selected.state.name:'上次选择的文件 '+selected.state.name+' 无法在刷新后恢复，请重新选择同一文件；文本草稿已保留。'));
        v.r.filePending.append(button('移除待上传文件',()=>{g.files.delete(scope(v.pid,v.cid));store.remove(fileKey(v));paintFile(v);},'ch-text-button'));
    }
    function chooseFile(v){
        if(!current(v))return;
        const input=E('input');input.type='file';
        // 这里保持单文件：这条链路给每篇论文配一个独立的上传回执，
        // 用于「上次没传完」的核对与幂等重试，一次塞多个会让回执失去归属。
        // 需要批量导入时用「文献」页的导入卡片，那里一次可以选多个。
        input.accept='.pdf,.docx,.doc,.txt,.md,.csv,.rtf';
        input.setAttribute('aria-label','选择待上传论文');
        input.onchange=async()=>{
            if(!input.files.length||!current(v))return;
            const candidate=input.files[0];
            // 压缩包会被后端展开成多篇论文，而这条链路每篇论文只挂一个
            // 上传回执；放进来会让「上次传完没有」无从判断。统一引导到
            // 文献页的批量导入，那边逐篇入库、逐篇汇报。
            if(/\.zip$/i.test(candidate.name||'')){
                fail(v,new Error('聊天里的「＋ 资料」一次只收一篇论文。要一次导入多篇或整个压缩包，请到「文献」页的导入区域，那里支持多选和 zip。'));
                return;
            }
            try{await window.SRA_RESOURCES?.checkFile(candidate);}catch(e){fail(v,e);return;}
            if(!current(v))return;
            const f=candidate,old=store.get(fileKey(v));
            // Every selection is new, even the same File, filename or contents.
            // An existing upload identity is only a retry candidate: its hash is
            // still verified before status lookup/upload, never by name alone.
            const state={name:f.name,selection_id:uid(),...(old?.name===f.name && old.hash && old.request_id ? {hash:old.hash,request_id:old.request_id} : {})};
            g.files.set(scope(v.pid,v.cid),{selection_id:state.selection_id,file:f,state:{...state}});
            store.set(fileKey(v),state);paintFile(v);
        };input.click();
    }
    async function uploadSelected(v,snapshot=attachment(v,{requireFile:true})){
        if(!snapshot)return;
        const saved={...snapshot.state},memory=snapshot.memory,f=memory?.file;
        if(!f)throw new Error('请重新选择待上传文件，再继续原项目；不会重新创建项目。');
        await window.SRA_RESOURCES?.checkFile(f);
        const hash=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',await f.arrayBuffer())),b=>b.toString(16).padStart(2,'0')).join('');
        if(saved.hash && saved.hash!==hash)throw new Error('文件内容与上次上传不同。请先核对原上传，或明确移除后另行导入。');
        const previous=saved.request_id;
        saved.hash=hash;saved.request_id=saved.request_id||'upload-'+uid();memory.state={...saved};
        if(store.get(fileKey(v))?.selection_id===saved.selection_id)store.set(fileKey(v),saved);
        const clearUploaded=()=>{if(store.get(fileKey(v))?.selection_id===saved.selection_id)store.remove(fileKey(v));if(g.files.get(scope(v.pid,v.cid))?.selection_id===saved.selection_id)g.files.delete(scope(v.pid,v.cid));paintFile(v);};
        if(previous){
            let state;
            try{state=await request(`/api/projects/${encodeURIComponent(v.pid)}/upload-requests/${encodeURIComponent(previous)}`);}catch(e){if(e.status!==404)throw e;}
            if(state?.status==='completed'){if(state.paper_id&&!v.paperIds.includes(state.paper_id))v.paperIds.push(state.paper_id);clearUploaded();window.dispatchEvent(new CustomEvent('sra:papers-changed',{detail:{projectId:v.pid}}));return;}
            if(state?.status==='processing')throw new Error('原上传仍在处理，请稍后核对并继续；未重新上传或解析。');
        }
        const fd=new FormData();fd.append('file',f);fd.append('request_id',saved.request_id);
        notice(v,'正在上传与解析所选资料；失败会保留归属和原请求编号，不会重建项目。');
        const response=await fetch(BASE+`/api/projects/${encodeURIComponent(v.pid)}/upload-paper`,{method:'POST',body:fd});const result=await response.json();
        if(!response.ok)throw new Error(result.detail || '上传未成功，文件与文字已保留，可在原项目重试。');
        if(response.status===202)throw new Error('原上传仍在处理中，请稍后核对并继续，不要另建项目。');
        if(result.paper_id&&!v.paperIds.includes(result.paper_id))v.paperIds.push(result.paper_id);
        clearUploaded();
        window.dispatchEvent(new CustomEvent('sra:papers-changed',{detail:{projectId:v.pid}}));
        if(result.parse_error)notice(v,'资料已保存，但正文未成功解析；后续仅按实际可读范围讨论，可到文献与资料核对。');
    }
    function confirmDomain(v){
        return new Promise(resolve=>{
            const dialog=E('dialog','case-dialog'),select=E('select');select.setAttribute('aria-label','确认研究领域');select.append(new Option('请选择最贴近的领域',''));
            for(const d of g.cap?.domains||[])select.add(new Option(d.label,d.value));
            // A local suggestion is not a persisted user fact until confirmed.
            const text=v.r.input.value;const guess=/联邦学习|大模型|人工智能|机器学习|RAG|智能体/.test(text)?'ai':/漏洞|攻击|隐私|威胁模型|密码/.test(text)?'security':/软件|系统|数据库|测试|性能/.test(text)?'computer_science':'';
            if([...select.options].some(o=>o.value===guess))select.value=guess;
            const finish=ok=>{dialog.close();dialog.remove();resolve(ok);};
            dialog.append(E('h3','','确认一个研究领域'),E('p','','只用于选择合适的研究支持，不改变你提供的条件；其他讨论设置可稍后调整。'),select,button('确认并继续提交',()=>{if(!select.value){select.focus();return;}v.r.domain.value=select.value;v.domainConfirmed=true;saveDraft(v);finish(true);}),button('返回编辑，不创建项目',()=>finish(false)));
            dialog.addEventListener('cancel',e=>{e.preventDefault();finish(false);},{once:true});v.root.append(dialog);dialog.showModal();select.focus();
        });
    }
    function statedMajorDomain(text){
        const subject=text.trim().replace(/^(?:(?:我)?(?:是|学(?:的是)?|读(?:的是)?|本科读)\s*)?/,'');
        return g.cap?.major_openings?.find(entry=>entry.aliases.some(alias=>
            subject.startsWith(alias) && /^(?:$|[，,。！；、\s]|的|专业|方向|学生|大[一二三四]|本科)/.test(subject.slice(alias.length))
        ))?.domain;
    }
    async function firstSend(v,text,{standaloneReply=false,readingGuide=null,catalogSelection=null,authorSelection=null}={}){
        if(v.busy || v.settingsSaving || !v.writable)return;
        if(standaloneReply && (!v.cid || v.pending))return;
        const composeVersion=standaloneReply ? null : v.inputVersion;
        if(v.pending && !v.pending.awaiting_upload){await resumePending(v,{requireSameInput:true,composeVersion});return;}
        if(!standaloneReply)try{attachment(v,{requireFile:true});}catch(e){fail(v,e);paintFile(v);return;}
        if(v.material?.teaching&&!v.cid){notice(v,'请继续原案例，或明确开始自己的研究；这里不会创建不可使用的对话。');return;}
        const majorDomain=!v.pid && !v.r.domain.value ? statedMajorDomain(text) : null;
        if(majorDomain && [...v.r.domain.options].some(option=>option.value===majorDomain)){
            v.r.domain.value=majorDomain;v.domainConfirmed=true;saveDraft(v);
        }
        if(!v.pid && !v.startPending && (!v.r.domain.value || !v.domainConfirmed)){if(v.domainDialog)return;v.domainDialog=true;const ok=await confirmDomain(v);v.domainDialog=false;if(!ok||!current(v))return;}
        v.busy=true;notice(v,"");paintHeader(v);
        try{
            const fullReading=standaloneReply ? null : v.fullReading;
            if(fullReading && (attachment(v) || v.planRequest))throw new Error("请先单独提交附件或方案操作，再通读当前原件。");
            let start=store.get("sra.ch.start."+scope(v.pid,null));
            if(v.cid && !v.pending?.awaiting_upload && !readingGuide){
                await settings(v,true);
                if(!current(v))return;
            }
            const fileToCheck=standaloneReply ? null : attachment(v);
            if(fileToCheck){
                const draft=v.pending?.body || start?.message;
                const selected=v.paperIds.slice();
                await request("/api/conversations/reading-target",{method:"POST",signal:v.reads.signal,body:{
                    project_id:v.pid || null,content:draft?.content || text,selected_paper_ids:selected
                }});
                if(!current(v))return;
                if(v.inputVersion!==composeVersion || attachment(v)?.state.selection_id!==fileToCheck.state.selection_id
                    || JSON.stringify(v.paperIds)!==JSON.stringify(selected)){
                    notice(v,'核对期间文字或资料选择已变化，请检查后重新发送。当前草稿与附件已保留。');return;
                }
            }
            if(!v.cid){
                if(!start){start={request_id:"create-"+uid(),project_id:v.pid,title:compactName(text,'待明确主题的研究'),domain:v.r.domain.value,conversation_title:discussionName(text,v.r.stage.value),...readSettings(v),message:{request_id:"message-"+uid(),content:text,selected_item_id:fullReading ? null : v.selectedItemId || null,selected_paper_ids:fullReading ? [fullReading.paper_id] : v.paperIds.slice(),...(fullReading ? {full_reading:fullReading} : {}),...(v.planRequest ? {plan_request:v.planRequest} : {})}};store.set("sra.ch.start."+scope(v.pid,null),start);}
                v.requests[start.message.request_id]={status:"creating"};
                merge(v,[{message_id:"pending:"+start.message.request_id,request_id:start.message.request_id,role:"user",content:start.message.content,optimistic:true}]);
                paintMessages(v,{force:true});
                const oldKey="sra.ch.start."+scope(v.pid,null), oldDraft=draftKey(v),oldScope=scope(v.pid,v.cid),oldFile=fileKey(v),fileSnapshot=attachment(v,{requireFile:true});
                const result=await request("/api/conversations/start",{method:"POST",body:Object.fromEntries(Object.entries(start).filter(([k])=>k!=="message"))});
                v.pid=result.project_id;v.cid=result.conversation_id;v.meta=result.conversation;v.startPending=false;
                if(fileSnapshot){
                    const id=fileSnapshot.state.selection_id,destination=store.get(fileKey(v));
                    if(destination && destination.selection_id!==id)throw new Error('该项目已有另一份待上传附件，未覆盖。请回到对应项目核对，原文件与文字仍保留。');
                    store.set(fileKey(v),fileSnapshot.state);g.files.set(scope(v.pid,v.cid),fileSnapshot.memory);
                    if(store.get(oldFile)?.selection_id===id)store.remove(oldFile);
                    if(g.files.get(oldScope)?.selection_id===id)g.files.delete(oldScope);
                }
                v.pending={body:start.message,awaiting_upload:!!fileSnapshot};v.planRequest=null;pendingSave(v);if(store.get(oldKey)?.request_id===start.request_id)store.remove(oldKey);
                if(start.message.full_reading){v.fullReading=null;paintPdfShortcut(v);}
                if(current(v)){g.app.adopt(v.pid,v.cid);g.folders.delete(v.pid);if(store.get(oldDraft)?.text?.trim()===start.message.content)store.remove(oldDraft);saveDraft(v);await projects();conversations(v.pid);}
                await uploadSelected(v,fileSnapshot);v.pending.awaiting_upload=false;if(!v.pending.body.full_reading)v.pending.body.selected_paper_ids=v.paperIds.slice();pendingSave(v);
                const data=await request(`/api/projects/${encodeURIComponent(v.pid)}/workspace?include_chat=false`);v.material=data;
                v.pending.body.expected_revision=data.workspace.revision;pendingSave(v);
                merge(v,[{message_id:"pending:"+start.message.request_id,request_id:start.message.request_id,role:"user",content:start.message.content,optimistic:true,request_status:"processing"}]);
                if(current(v)){saveDraft(v);setSettings(v,v.meta);paintHeader(v);paintMessages(v,{force:true});}
                await postMessage(v,v.pending.body,false,composeVersion);
            }else{
                if(v.pending?.awaiting_upload){await uploadSelected(v);await refreshMaterials(v);v.pending.awaiting_upload=false;v.pending.body.selected_paper_ids=v.paperIds.slice();v.pending.body.expected_revision=v.material.workspace.revision;pendingSave(v);await postMessage(v,v.pending.body,false,composeVersion);return;}
                if(!standaloneReply)await uploadSelected(v);
                await refreshMaterials(v);if(standaloneReply && !current(v))return;
                const directionReference=!authorSelection && directionFollow.test(text) && store.get(directionKey(v));
                const directionSource=!standaloneReply && !readingGuide && !fullReading && store.get(directionSourceKey(v));
                const body={request_id:"message-"+uid(),content:text,selected_item_id:standaloneReply || fullReading ? null : v.selectedItemId || null,selected_paper_ids:fullReading ? [fullReading.paper_id] : standaloneReply ? [] : v.paperIds.slice(),expected_revision:v.material.workspace.revision,...(!standaloneReply && v.planRequest ? {plan_request:v.planRequest} : {}),...(readingGuide ? {reading_guide:readingGuide} : {}),...(fullReading ? {full_reading:fullReading} : {}),...(directionReference ? {direction_reference:directionReference} : {})};
                if(directionSource)body.direction_source=directionSource;
                if(catalogSelection)body.catalog_selection=catalogSelection;
                if(authorSelection)body.author_selection=authorSelection;
                if(!standaloneReply)v.planRequest=null;
                v.pending={body,...(standaloneReply ? {standaloneReply:true} : {})};pendingSave(v);
                if(fullReading){v.fullReading=null;paintPdfShortcut(v);}
                merge(v,[{message_id:"pending:"+body.request_id,request_id:body.request_id,role:"user",content:text,optimistic:true,request_status:"processing"}]);
                if(current(v)){saveDraft(v);paintMessages(v,{force:true});}
                await postMessage(v,body,false,composeVersion);
            }
        }catch(e){
            v.startPending=!v.cid && !!store.get("sra.ch.start."+scope(v.pid,null));
            // A failed create is not a running generation. Keep its stable create
            // identity and original input for an explicit retry, never a fake wait.
            for(const r of Object.values(v.requests))if(r.status==='creating'){r.status='not_submitted';r.error='项目或对话尚未建立，输入已保留；请核对后重试。';}
            if(v.pending?.awaiting_upload){v.requests[v.pending.body.request_id]={status:'not_submitted',error:'项目与对话已建立，资料尚未确认上传成功；文字保留，继续时核对原上传。'};pendingSave(v);}
            if(current(v)){paintMessages(v);fail(v,e);}
        }
        finally{v.busy=false;paintHeader(v);}
    }
    async function retry(v,rid){if(v.busy || v.remoteBusy)return;await postMessage(v,{request_id:rid},true);}
    async function restartRound(v,rid){
        if(v.busy || v.remoteBusy)return;
        if(!window.confirm("重新发起本次生成会再次调用模型，可能产生费用。原失败记录和正式材料会保留；新内容只作为待审阅草案。是否继续？"))return;
        v.busy=true;paintHeader(v);
        try{const data=await request(path(v,`/requests/${encodeURIComponent(rid)}/restart`),{method:"POST",body:{acknowledge_model_cost:true,wait_for_completion:false}});
            if(!current(v))return;applyResponse(v,data);await checkRequest(v,rid,true);if(data.status==="completed"){await newMessages(v);await refreshMaterials(v);}
        }catch(e){if(current(v)){await checkRequest(v,rid,true);const child=v.requests[rid]?.recovery_request_id;if(child)await checkRequest(v,child,true);else fail(v,e);}}
        finally{v.busy=false;if(current(v)){paintHeader(v);paintMessages(v);schedule(v);}}
    }
    async function resend(v){if(v.busy || v.remoteBusy || !v.pending)return;if(v.pending.awaiting_upload){await firstSend(v,v.pending.body.content);return;}await resumePending(v);}
    function chooseOpening(v,mode){
        if(!current(v)||v.r.onboarding.hidden)return;
        v.onboardingMode=mode;
        v.r.mode.value='beginner';
        v.r.openingPrompt.textContent=mode==='major'?'你学的是什么专业？':
            '你对什么有点好奇？可以用日常语言说，例如「我想知道，卫星能不能看出海水里的叶绿素变化」。';
        v.r.openingPrompt.hidden=false;
        saveDraft(v);
        v.r.input.focus();
    }
    function directionCards(v,message){
        const snapshot=message.direction_discovery, group=E('div','ch-direction-list');
        if(snapshot.catalog){group.append(majorCatalog(v,message,snapshot.catalog));return group;}
        const selected=snapshot.selected_question;
        const practice=snapshot.practice;
        const exercise=practice && !message.historical_project_context ? directionPractice(v,message,practice) : null;
        const result=snapshot.author_search || snapshot.official_challenges || snapshot.candidates?.length || snapshot.challenge_only?.length || selected || exercise;
        if(result)group.append(window.SRA_DIRECTION_SOURCES.mount(v,message,{
            E,button,current,path,request,textError,activateDirectionSource,sourceLink,openDirectionSource,
            openDirectionTeam,openChallenge,challengeCard,challengeProgress,challengeStatus,figurePreview,openOriginal,
            refreshMaterials,exercise,BASE,firstSend,panel,pageMessages
        }));
        for(const problem of snapshot.problems || [])group.append(E('p','ch-warning',problem));
        if(!message.historical_project_context && v.writable && ['offer','error'].includes(snapshot.status)){
            const retry=button(snapshot.status==='offer'?'查找相关方向':'重新查找相关方向',
                ()=>selected ? searchCatalogQuestion(v,selected.selection.message_id,selected) :
                    firstSend(v,'查找相关方向',{standaloneReply:true}));
            retry.disabled=v.busy || v.remoteBusy;
            if(snapshot.status==='offer'){
                const offer=E('div','ch-direction-offer');
                const interests=E('div','ch-opening-interests');
                for(const item of snapshot.interests || []){
                    const preview=E('section','ch-direction-card');
                    preview.append(E('h3','',item.name));
                    if(item.explanation)preview.append(E('p','',item.explanation));
                    if(item.advice)preview.append(E('p','muted','可以先做：'+item.advice));
                    if((snapshot.interests || []).length>1){
                        const choose=button('查找这个方向',()=>firstSend(v,`我想研究${item.name}。帮我找找相关方向。`,{standaloneReply:true}));
                        choose.setAttribute('aria-label','查找这个方向：'+item.name);
                        choose.disabled=retry.disabled;preview.append(choose);
                    }
                    interests.append(preview);
                }
                group.append(interests);
                offer.append(retry,E('span','small muted','查找相关团队、论文和官方竞赛榜题'));
                group.append(offer);
            }else group.append(retry);
        }
        if(['error','empty','blocked'].includes(snapshot.status) && v.material?.papers?.length){
            group.append(button('浏览项目已有文献',()=>openMaterial(v,'papers')));
        }
        if(snapshot.figure_reading?.figure)group.append(sourceLink(snapshot.figure_reading.figure.source_url,'核对'+snapshot.figure_reading.figure.label+'原图与图注'));
        if(snapshot.discussed_source)group.append(sourceLink(snapshot.discussed_source.url,'核对 · '+snapshot.discussed_source.title));
        if(exercise)group.append(exercise.host);
        return group;
    }
    function directionPractice(v,message,exercise){
        v.directionPractices??=new Map();
        const id=message.message_id, endpoint=path(v,`/messages/${encodeURIComponent(id)}/practice`);
        if(!v.directionPractices.has(id))v.directionPractices.set(id,{});
        const state=v.directionPractices.get(id), host=E('section','ch-practice');
        const status=E('p','ch-practice-status');status.setAttribute('role','status');
        const start=button('读一段原文，开始对照',()=>open(true),'btn ch-card-primary');
        start.dataset.directionSource=id+':practice';
        const read=button(exercise.reading.action,()=>open(true),'ch-text-button');
        read.dataset.directionSource=id+':practice-reading';
        const savedFields={object:'研究对象',materials:'材料范围',method:'比较方法',output:'预期产出',unknowns:'仍待核对'};
        state.render=draw;
        if(!state.data&&!state.loading)load();
        draw();
        return {start,read,host};

        async function load(){
            state.loading=true;
            try{state.data=await request(endpoint);state.error='';}
            catch(e){state.error=textError(e);}
            finally{state.loading=false;if(current(v))state.render();}
        }
        async function open(showReading){
            if(!current(v))return;
            state.open=true;state.editingCandidate=false;
            if(!state.data&&!state.loading)await load();
            state.render();
            if(showReading){
                const reading=(state.data?.exercise || exercise).reading;
                const source=openDirectionSource(v,'研究资料导读');
                source.replaceChildren(E('h3','',reading.title),E('p','muted',reading.credit),
                    E('p','',reading.location),E('p','',reading.prompt),E('blockquote','ch-practice-quotation',reading.excerpt),
                    ...(reading.url ? [sourceLink(reading.url,'打开定位原文')] : []),
                    ...(reading.publication_url ? [sourceLink(reading.publication_url,'查看出版页与下载入口')] : []));
            }
            host.scrollIntoView({block:'nearest'});
        }
        function setStatus(text,error=false){
            state.feedback=text;state.errorStatus=error;
            const target=state.status;
            target.textContent=text;target.classList.toggle('ch-warning',error);
        }
        async function update(action,payload={},onSaved){
            if(!current(v)||!v.writable||state.saving)return;
            state.saving=true;setStatus('正在保存…');
            try{
                state.data=await request(endpoint,{method:'PUT',body:{action,revision:state.data.revision,...payload}});
                onSaved?.();
                if(current(v)){setStatus(action==='save'?'观察已保存。':'已保存。');state.render();}
            }catch(e){if(current(v))setStatus('未保存。当前输入已保留。'+textError(e),true);}
            finally{state.saving=false;}
        }
        function input(label,value,change,{hint='',limit=500,rows=2}={}){
            const field=E('textarea','ch-practice-input');field.setAttribute('aria-label',label);
            field.rows=rows;field.maxLength=limit;field.value=value || '';field.placeholder=hint;
            field.readOnly=!v.writable;field.oninput=()=>change(field.value);
            return field;
        }
        function draw(){
            state.status=status;
            status.textContent=state.feedback || (state.data?.saved_at?'已恢复上次保存的观察与引文。':'');
            status.classList.toggle('ch-warning',!!state.errorStatus);
            host.replaceChildren(E('h4','','我的练习'));
            const data=state.data;
            if(!state.open){
                host.append(E('p','muted',data?.saved_at?'观察已保存。':data?'已备好两段材料。':'正在读取练习进度…'));
                if(data?.saved_at)host.append(button('继续这份对照',()=>open(false)));
                return;
            }
            if(!data){
                host.append(E('p','muted',state.error || '正在读取练习…'));
                if(state.error)host.append(button('重新读取',load));
                return;
            }
            const config=data.exercise;
            host.append(E('h3','',config.title));
            if(config.notice)host.append(E('p','ch-warning',config.notice));
            for(const note of data.source_notices || [])host.append(E('p','ch-warning',note));
            if(state.editingCandidate && data.candidate){candidateEditor(config,data);return;}
            host.append(E('p','muted',config.reading.prompt));
            const raw=state.observation??=structuredClone(data.observation || {sides:[{fields:{},citation:''},{fields:{},citation:''}],observation:''});
            const marks=config.materials.map((source,index)=>{
                const mark='AB'[index], article=E('article','ch-practice-material');
                article.append(E('h4','',mark+' · '+source.name),E('p','muted small',source.credit+' · '+source.version),
                    E('p','muted small',source.location+' · 核对 '+source.checked));
                if(source.context)article.append(E('p','ch-practice-context',source.context));
                article.append(E('blockquote','ch-practice-quotation',source.excerpt));
                if(source.unavailable)article.append(E('p','ch-warning',source.unavailable));
                if(source.url)article.append(sourceLink(source.url,'打开出处 '+mark));
                return article;
            });
            const originals=E('div','ch-practice-originals');originals.append(...marks);
            host.append(originals,E('p','muted small',config.boundary));
            const table=E('table','ch-practice-table'), head=table.createTHead().insertRow(), body=table.createTBody();
            for(const label of ['比较字段','材料 A','材料 B'])head.append(E('th','',label));
            for(const field of [...config.fields,{id:'citation',label:'哪句话支持你的判断？'}]){
                const row=body.insertRow(), label=E('th','',field.label);label.scope='row';row.append(label);
                raw.sides.forEach((side,index)=>{
                    const mark='AB'[index], cell=row.insertCell(), citation=field.id==='citation';
                    const change=value=>{if(citation)side.citation=value;else side.fields[field.id]=value;};
                    const editor=input(mark+' · '+field.label,citation ? side.citation : side.fields[field.id],change,
                        {hint:citation?'可摘引对应原文中的一句':'写下你读到的内容',limit:citation?1000:500});
                    cell.append(E('span','ch-practice-mobile-label','材料 '+mark),editor);
                    if(citation && v.writable)cell.append(button('引用'+mark+'原文',()=>{
                        change(config.materials[index].excerpt);editor.value=side.citation;editor.focus();
                    },'ch-text-button'));
                    if(field.choices?.length && v.writable){
                        const choices=E('select','ch-practice-select');choices.setAttribute('aria-label',mark+' · '+field.label+' 快捷标注');
                        choices.append(new Option('快捷标注',''),...field.choices.map(text=>new Option(text,text)));
                        choices.onchange=()=>{if(choices.value){change(choices.value);editor.value=choices.value;}choices.value='';};
                        cell.append(choices);
                    }
                });
            }
            host.append(table,E('h4','','我的观察'),E('p','muted',config.observation_hint),
                input('我的观察',raw.observation,value=>raw.observation=value,{limit:2000,rows:3}),status);
            if(!v.writable)return;
            const controls=E('div','ch-direction-actions');
            controls.append(button('保存我的观察',()=>update('save',{observation:raw}),'btn ch-card-primary'));
            if(data.saved_at){
                controls.append(button('继续观察',()=>host.querySelector('[aria-label="我的观察"]')?.focus(),'ch-text-button'),
                    button('缩小问题范围',()=>{state.narrow=true;draw();host.querySelector('[aria-label="收窄后的范围"]')?.focus();},'ch-text-button'),
                    button(data.candidate?'打开候选研究问题':'形成候选研究问题',()=>{
                        if(data.candidate){state.editingCandidate=true;draw();return;}
                        if(JSON.stringify(data.observation)!==JSON.stringify(raw)){
                            setStatus('请先保存当前修改，再用这份观察形成候选。',true);return;
                        }
                        update('generate',{},()=>state.editingCandidate=true);
                    }));
            }
            host.append(controls);
            if(data.scope)host.append(E('p','muted','已保存的范围：'+data.scope));
            if(state.narrow)host.append(input('收窄后的范围',state.scopeInput??data.scope,value=>state.scopeInput=value,
                {hint:config.scope_hint,limit:200}),button('保存收窄范围',()=>update('narrow',{scope:state.scopeInput??data.scope},()=>state.narrow=false)));
        }
        function candidateEditor(config,data){
            const draft=data.candidate, values=state.candidateValues??={...draft.values};
            const frozen=draft.observation;
            host.append(E('h3','','候选研究问题草稿'),E('p','muted',data.applied_item_id?'已确认到正式研究问题。':'核对并编辑草稿。保存草稿后可以明确确认。'));
            const basis=E('section','ch-practice-basis');
            basis.append(E('h4','','参考题目，可结合你的观察修改'),E('p','','你保存的观察'),E('p','',frozen.observation));
            if(draft.scope)basis.append(E('p','','收窄范围：'+draft.scope));
            config.materials.forEach((m,i)=>basis.append(E('p','muted',m.name+' · '+m.version+' · '+(frozen.sides[i].citation || '本栏未选引文'))));
            host.append(basis);
            for(const [key,label] of Object.entries({title:'候选题目',...savedFields})){
                const wrapper=E('label','ch-practice-candidate-field');
                const field=input(label,values[key],value=>values[key]=value,{limit:key==='title'?200:1200});
                field.readOnly=!v.writable||!!data.applied_item_id;
                wrapper.append(E('span','',label),field);host.append(wrapper);
            }
            const actions=E('div','ch-direction-actions');
            actions.append(button('返回对照',()=>{state.editingCandidate=false;draw();}));
            if(!data.applied_item_id&&v.writable){
                actions.append(button('保存候选草稿',()=>update('save_candidate',{candidate:values})),
                    button('放弃候选草稿',()=>update('discard',{},()=>{state.editingCandidate=false;state.candidateValues=null;}),'ch-text-button'),
                    button('确认这个研究问题',async()=>{
                        if(Object.keys(values).some(key=>values[key].trim()!==draft.values[key])){
                            setStatus('请先保存修改后的候选草稿。',true);return;
                        }
                        await adopt(v,draft.suggestion_id);
                        if(current(v))await load();
                    },'btn ch-card-primary'));
            }
            host.append(E('p','muted small',config.boundary),status,actions);
        }
    }
    function searchCatalogQuestion(v,messageId,question){
        return firstSend(v,'查这个问题的论文、团队和榜题：'+question.title,{
            standaloneReply:true,catalogSelection:{message_id:messageId,question_id:question.id},
        });
    }
    function majorCatalog(v,message,catalog){
        const box=E('section','ch-major-catalog');
        const key='sra.ch.major-catalog.'+scope(v.pid,v.cid)+'.'+message.message_id;
        const state=store.get(key,{all:false,expanded:null,selected:null});
        const total=catalog.directions.length, featured=new Set(catalog.featured);
        const short=catalog.featured.length<total;
        function update(changes,focus){
            Object.assign(state,changes);
            store.set(key,state);
            draw();
            if(focus)box.querySelector(`[data-catalog-control="${CSS.escape(focus)}"]`)?.focus({preventScroll:true});
        }
        function draw(){
            box.replaceChildren(E('h3','',catalog.name+'研究方向'));
            const basis=E('details','ch-catalog-basis');
            basis.open=!!state.basis;
            basis.append(E('summary','','方向依据'),E('p','',catalog.basis_note));
            for(const item of catalog.basis)basis.append(sourceLink(item.url,item.label),E('p','muted',item.note));
            basis.ontoggle=()=>{state.basis=basis.open;store.set(key,state);};
            const toolbar=E('div','ch-direction-actions');
            if(short){
                const toggle=button(state.all?'收起其余方向':`查看全部 ${total} 个方向`,()=>{
                    const hideExpanded=state.all&&!featured.has(state.expanded);
                    update({all:!state.all,...(hideExpanded?{expanded:null}:{})},'all');
                });
                toggle.dataset.catalogControl='all';toggle.setAttribute('aria-expanded',String(state.all));
                toolbar.append(toggle);
            }
            toolbar.append(basis);box.append(toolbar);
            const selected=catalog.directions.flatMap(d=>d.questions).find(q=>q.id===state.selected);
            const choice=selected ? E('div','ch-question-selection') : null;
            if(choice){
                const controls=E('div','ch-direction-actions');
                choice.append(E('p','','当前选择'),E('h4','',selected.title),E('p','',selected.starter));
                if(!message.historical_project_context&&v.writable){
                    const start=button('查这个问题的论文、团队和榜题',()=>searchCatalogQuestion(v,message.message_id,selected));
                    start.disabled=v.busy||v.remoteBusy||v.optionSending;
                    controls.append(start,button('我想换个问法',()=>preparePlanInput(v,'我想研究'+selected.title,null),'ch-text-button'));
                }
                choice.append(controls);
                const expanded=catalog.directions.find(d=>d.id===state.expanded);
                if(!expanded?.questions.some(q=>q.id===selected.id))box.append(choice);
            }
            const grid=E('div','ch-major-grid');
            const directions=state.all||!short ? catalog.directions : catalog.directions.filter(d=>featured.has(d.id));
            for(const direction of directions){
                const entry=E('section','ch-major-direction');
                const open=state.expanded===direction.id;
                if(open)entry.classList.add('ch-major-expanded');
                const toggle=button(direction.name,()=>update({expanded:open?null:direction.id},direction.id),'ch-major-name');
                toggle.dataset.catalogControl=direction.id;toggle.setAttribute('aria-expanded',String(open));
                entry.append(toggle,E('p','muted',direction.description));
                if(open){
                    const options=E('div','ch-major-questions');
                    for(const question of direction.questions){
                        const row=E('section','ch-major-question');
                        const select=button(question.title,()=>update({selected:question.id},question.id),'ch-major-name');
                        select.dataset.catalogControl=question.id;select.setAttribute('aria-pressed',String(state.selected===question.id));
                        row.append(select,E('p','','第一步：'+question.starter));options.append(row);
                    }
                    entry.append(options);
                    if(choice&&direction.questions.some(q=>q.id===selected.id))entry.append(choice);
                }
                grid.append(entry);
            }
            box.append(grid);
            if(!selected&&!message.historical_project_context&&v.writable){
                box.append(button('我想换个问法',()=>preparePlanInput(v,'我想研究',null),'ch-text-button'));
            }
        }
        draw();
        return box;
    }
    function challengeProgress(v,message){
        const status=v.requests[message.request_id]?.status || message.request_status;
        return ['failed','interrupted'].includes(status)?'官方榜题核对中断，已保留论文结果。':'正在核对官方榜题来源…';
    }
    function challengeStatus(official){
        const checked=official.last_success_at ? ' 上次成功核对：'+official.last_success_at.slice(0,10)+'。' : '';
        if(official.status==='error')return '本次未能更新官方榜题。'+(official.error || '')+'。'+checked;
        if(official.status==='not_covered')return '已收录榜题中暂无直接匹配。';
        const matches=Object.keys(official.by_topic || {}).length;
        if(official.status==='snapshot')return '本次查询已收录的官方快照。'+
            (matches?'':' 暂未找到直接相关的榜题。')+checked;
        return matches?'已核对接入的官方榜题来源。':'本次已查询的官方来源中，暂未找到与这些方向直接相关的榜题。';
    }
    function challengePath(v,message,challenge,action){
        return path(v,`/messages/${encodeURIComponent(message.message_id)}/challenges/${encodeURIComponent(challenge.id)}/${action}`);
    }
    function challengeCard(v,message,challenge,back){
        const entry=E('section','ch-challenge-card'), controls=E('div','ch-direction-actions');
        entry.append(E('strong','',challenge.name),E('span','ch-challenge-badge',challenge.event_status),
            E('p','muted',`${challenge.issuer} · ${challenge.edition} · ${challenge.topic_number}`),
            E('p','','为什么相关：'+challenge.reason));
        if(challenge.event_status.startsWith('已截止'))entry.append(E('p','',challenge.starter));
        if(challenge.event_status==='报名中')entry.append(E('p','','报名截止：'+challenge.deadline));
        const checked=challenge.last_success_at || message.direction_discovery?.official_challenges?.last_success_at;
        if(challenge.static_snapshot)entry.append(E('p','muted','人工核验快照 · '+challenge.verified_at));
        else if(checked)entry.append(E('p','muted','来源核对：'+checked.slice(0,10)));
        const view=button('查看榜题原文',()=>openChallenge(v,message,challenge,back));
        view.dataset.directionSource=message.message_id+':'+challenge.id;
        controls.append(view);
        if(back)controls.append(button('看相关论文和团队',back));
        if(!message.historical_project_context && v.writable)controls.append(challengeSave(v,message,challenge));
        entry.append(controls);
        return entry;
    }
    function challengeSave(v,message,challenge){
        const save=button('保存为项目线索',async()=>{
            save.disabled=true;
            try{
                const result=await request(challengePath(v,message,challenge,'save'),{method:'POST'});
                const note=result.already_added?'项目中已保存这道榜题。':'已保存为项目线索。';
                notice(v,note);
                const status=save.closest('.ch-direction-source')?.querySelector('[data-challenge-save-status]');
                if(status)status.textContent=note;
            }catch(e){fail(v,e);}finally{save.disabled=false;}
        });
        return save;
    }
    function sourceLink(url,label){
        const a=E('a','',label);a.href=url;a.target='_blank';a.rel='noopener noreferrer';return a;
    }
    function figureImage(figure){
        const image=E('img','ch-figure-image');
        image.alt=figure.label+' · '+figure.short_caption;
        image.width=figure.width;image.height=figure.height;
        const media=E('div','ch-figure-viewport'), missing=E('p','muted','图片加载失败。仍可查看图注和出版方原图。');
        missing.hidden=true;missing.setAttribute('role','status');
        image.addEventListener('error',()=>{image.hidden=true;missing.hidden=false;});
        media.append(image,missing);image.src=figure.asset_url;
        return media;
    }
    function activateDirectionSource(v,message,candidate,view){
        if(message.historical_project_context)return;
        const reference={message_id:message.message_id,candidate_id:candidate.id,view};
        store.set(directionSourceKey(v),reference);
        if(view==='paper'||view==='figure')store.set(directionKey(v),candidate.id);
        for(const task of v.r.messages.querySelectorAll('[data-figure-task]'))
            task.hidden=view!=='figure' || task.dataset.figureTask!==message.message_id+':'+candidate.id;
    }
    function clearDirectionSource(v){
        store.remove(directionSourceKey(v));
        for(const task of v.r.messages.querySelectorAll('[data-figure-task]'))task.hidden=true;
    }
    function figurePreview(v,message,candidate){
        const {figure}=candidate, box=E('section','ch-figure-preview'), preview=E('figure');
        const key=message.message_id+':'+candidate.id;
        preview.append(figureImage(figure),E('figcaption','',figure.label+' · '+figure.short_caption));
        const view=button('带我看懂这张图',()=>openDirectionFigure(v,message,candidate));
        view.dataset.directionSource=key+':figure';
        const task=E('div','ch-figure-task');
        task.dataset.figureTask=key;task.setAttribute('role','status');
        const active=store.get(directionSourceKey(v));
        task.hidden=!active || active.view!=='figure' || active.message_id+':'+active.candidate_id!==key;
        task.append(E('strong','',figure.label+' · 看图小任务'),E('p','',figure.task),
            E('p','muted','可以在下方继续问这张图。'),
            button('结束读图',()=>clearDirectionSource(v),'ch-text-button'));
        const lead=E('div','ch-figure-lead');
        lead.append(preview,view);
        box.append(lead,task);
        return box;
    }
    function openDirectionFigure(v,message,candidate){
        if(!current(v))return;
        const figure=candidate.figure, source=openDirectionSource(v,'论文原图');
        const media=figureImage(figure);
        const zoom=button('放大原图',()=>{
            const enlarged=media.classList.toggle('ch-figure-enlarged');
            zoom.textContent=enlarged?'适合宽度':'放大原图';
            zoom.setAttribute('aria-pressed',String(enlarged));
            if(!enlarged)media.scrollLeft=0;
        });
        zoom.setAttribute('aria-pressed','false');
        source.replaceChildren(E('h3','',figure.label+' · '+figure.short_caption),E('p','',candidate.work.title),
            E('p','',figure.authors.join('、')+' · '+figure.year),
            media,zoom,E('h4','','中文读图提示'),E('p','',figure.task),E('h4','','原始图注'),
            E('p','ch-original-caption',figure.caption),sourceLink(figure.source_url,'出版方图号与图注'),
            sourceLink(figure.original_url,'打开出版方原图'),sourceLink(figure.license_url,figure.license),
            sourceLink(figure.license_source,'出版方许可声明（版权栏）'),
            E('p','muted','© '+figure.year+' '+figure.authors.join('、')+'。出版方原图，按屏幕缩放显示。'));
        activateDirectionSource(v,message,candidate,'figure');
    }
    function openChallenge(v,message,challenge,back){
        if(!current(v))return;
        const source=openDirectionSource(v,'官方榜题原文');
        activateDirectionSource(v,message,challenge,'challenge');
        const latest=E('div','ch-challenge-latest'), status=E('p','ch-direction-save-status');
        latest.setAttribute('aria-live','polite');
        status.dataset.challengeSaveStatus='';
        status.setAttribute('role','status');
        if(challenge.registration_label){
            source.replaceChildren(E('h3','',challenge.name),E('p','',challenge.edition+' · '+challenge.topic_number),
                E('p','','发榜单位 · '+challenge.issuer),E('h4','','为什么相关'),E('p','',challenge.reason),
                E('p','',challenge.starter),E('h4','','看哪段原文'),E('p','',challenge.requirements),
                ...challenge.sources.map(s=>sourceLink(s.url,s.location)),E('h4','','来源与时间'),
                E('p','',challenge.event_status+' · '+challenge.registration_label),
                E('p','',challenge.deadline_note),E('p','muted','中国农业大学通知发布于 '+challenge.published_at));
        }else source.replaceChildren(E('h3','',challenge.name),E('p','',challenge.edition+' · '+challenge.topic_number),
            E('p','','推荐时状态：'+challenge.event_status),
            E('p','','发榜单位：'+challenge.issuer),E('p','','赛事主办方：'+challenge.organizers),
            E('p','', (challenge.static_snapshot?'高校通知发布于 ':'发布日期（原公告）：')+challenge.published_at),
            E('p','','报名截止：'+(challenge.deadline?challenge.deadline+' 前':'待核实')),
            E('p','muted',challenge.deadline_note),E('h4','','官方需求摘要'),E('p','',challenge.requirements),
            E('p','','要求提交：'+challenge.deliverables),E('h4','','公告与附件'),
            ...challenge.sources.map(s=>sourceLink(s.url,s.location)));
        if(challenge.static_snapshot){
            source.append(E('p','muted',challenge.verification+' · '+challenge.verified_at));
            if(!challenge.registration_label)source.append(E('p','',challenge.starter));
        }
        if(back)source.append(button('看相关论文和团队',()=>{
            panel(v,false,{restore:false});
            clearDirectionSource(v);
            back();
        }));
        if(!message.historical_project_context && v.writable){
            const refresh=button('刷新官方状态',async()=>{
                refresh.disabled=true;latest.textContent='正在核对官方通知…';
                try{
                    const result=await request(challengePath(v,message,challenge,'refresh'),{method:'POST'});
                    if(!current(v)||!latest.isConnected)return;
                    latest.replaceChildren(E('p','',result.status==='updated'
                        ? '最新状态：'+result.challenge.event_status : challengeStatus({...result,by_topic:{[challenge.id]:[challenge]}})));
                    if(result.status==='updated' && result.challenge.finished_notice){
                        const n=result.challenge.finished_notice;
                        latest.append(sourceLink(n.url,n.label+' · '+n.published_at));
                    }else if(result.status==='updated' && result.challenge.registration_evidence){
                        const n=result.challenge.registration_evidence;
                        latest.append(sourceLink(n.url,'最新报名通知 · '+n.published_at));
                    }
                }catch(e){if(latest.isConnected)latest.textContent=textError(e);}
                finally{refresh.disabled=false;}
            });
            const controls=E('div','ch-direction-actions');
            controls.append(challengeSave(v,message,challenge));
            if(challenge.finished_notice)controls.append(refresh);
            source.append(controls);
        }
        source.append(status,latest);
    }
    function openDirectionTeam(v,message,team){
        if(!current(v))return;
        const source=openDirectionSource(v,team.is_person?'参考作者与署名依据':'团队与作品依据');
        activateDirectionSource(v,message,team,'team');
        if(team.is_person || team.works){
            source.replaceChildren(E('h3','',team.name),E('h4','','为什么相关'),E('p','',team.reason),
                E('p','muted',team.listed_work_found?'本次书目检索命中关联作品。':'独立来源 · 本轮未命中对应作品，不能据此推断其他论文的作者归属。'),
                E('h4','','看哪段原文'));
            if(team.is_person){
                source.append(sourceLink(team.publication_url,team.publication+' · PDF 第 1 页'),
                    E('p','','论文发表时署名 · '+team.affiliation),
                    sourceLink(team.position_url,'学校人员页所列任职 · '+team.position),
                    sourceLink(team.source_url,team.source_location),
                    E('p','muted','作者主页提供 Google Scholar 链接，目标页未核实。'));
            }else{
                source.append(sourceLink(team.source_url,'打开学院成果介绍 · 图 2、图 3'),E('p','',team.source_location),
                    E('h4','','团队公开作品 · IEEE Transactions on Smart Grid'));
                for(const w of team.works){
                    source.append(sourceLink('https://doi.org/'+w.doi,w.title),E('p','',w.authors.join('、')),
                        sourceLink('https://api.openalex.org/works/https://doi.org/'+w.doi,'在线书目日期（OpenAlex）· '+w.date),
                        sourceLink('https://api.crossref.org/works/'+w.doi,'卷期（Crossref）· '+w.issue));
                }
                source.append(E('p','muted','出版方在线首发日待核实。卷期年份以期刊记录为准。'));
            }
            source.append(E('h4','','来源与时间'),E('p','muted',team.kind+' · 人工核对于 '+team.verified_at));
            return;
        }
        source.replaceChildren(E('h3','',team.name),E('p','muted',team.kind+' · 核对日期 '+team.verified_at),
            E('h4','','与当前问题的关联'),E('p','',team.reason),
            E('p','','项目页位置：'+team.source_location),
            sourceLink(team.source_url,'打开团队项目页和关联证据'),
            sourceLink(team.publication_url,(team.reading_hint?'核对相关论文 · ':'打开项目页所列论文 · ')+team.publication));
        if(team.reading_hint)source.append(E('p','muted',team.listed_work_found?
            '本次检索命中对应论文。项目说明仅证明该团队当时发布了这份数据集。':'本次检索未命中对应论文，以上为按研究主题匹配的独立项目资料。'));
        else if(!team.listed_work_found)source.append(E('p','muted','这是独立核对的团队资料。本轮论文作者的团队归属仍待核对。'));
    }
    function openDirectionSource(v,title){
        showOriginal(v,false);
        v.materialOpenRead=(v.materialOpenRead||0)+1;
        v.r.panel.removeAttribute('aria-busy');
        panel(v,true,{refresh:false});
        const source=v.r.directionSource;
        source.setAttribute("aria-label",title);
        v.r.materialScroll.hidden=v.r.materialTabs.hidden=true;
        v.r.panelTitle.textContent=title;
        source.hidden=false;source.scrollTop=0;v.r.panel.scrollTop=0;
        return source;
    }
    function panel(v,open,{refresh=true,restore=true}={}){
        if(!current(v))return;
        const wasOpen=!v.r.panel.hidden,center=v.root.querySelector('.ch-center');
        if(open){closePopups();if(!wasOpen){v.panelOrigin=document.activeElement;v.panelChatTop=v.r.messages.scrollTop;}
            v.r.panel.hidden=false;v.r.panelToggle.setAttribute('aria-expanded','true');center.inert=innerWidth<=900;
            v.r.panel.setAttribute('role',innerWidth<=900?'dialog':'complementary');if(innerWidth<=900)v.r.panel.setAttribute('aria-modal','true');
            selectMaterialTab(v,v.materialTab||'overview',{reset:false});if(refresh)refreshMaterials(v).catch(e=>fail(v,e));if(!wasOpen)v.r.panelClose.focus({preventScroll:true});
        }else{const overlay=innerWidth<=900 || v.root.querySelector('.ch-shell').classList.contains('reading-wide');v.materialOpenRead=(v.materialOpenRead||0)+1;v.r.panel.removeAttribute('aria-busy');v.r.panel.hidden=true;v.r.panelToggle.setAttribute('aria-expanded','false');center.inert=false;v.root.querySelector('.ch-shell').classList.remove('reading-wide','pdf-wide');v.r.panelWide.textContent='扩大阅读';
            if(!v.r.directionSource.hidden)showOriginal(v,false);
            if(restore){
                if(overlay)v.r.messages.scrollTop=v.panelChatTop??v.r.messages.scrollTop;
                const key=v.panelOrigin?.dataset.directionSource;
                const recreated=key && v.r.messages.querySelector(`[data-direction-source="${CSS.escape(key)}"]`);
                const target=v.panelOrigin?.isConnected&&!v.panelOrigin.closest('[hidden]')?v.panelOrigin:recreated || v.r.panelToggle;
                target.focus({preventScroll:true});
            }
        }
    }
    function visibleContent(v,content){for(const p of v.material?.papers || [])content=content.split(p.paper_id).join(`${p.authors?.[0] || p.title}（${p.year || '年份待核对'}）`);for(const item of v.material?.workspace?.items || [])content=content.split(item.item_id).join(item.title);return content.replace(/参考论文 ID：/g,"参考资料：");}
    function paintPdfShortcut(v){
        const host=v.r.pdfShortcut;
        host.replaceChildren();
        if(v.fullReading){
            const title=v.material?.papers.find(p=>p.paper_id===v.fullReading.paper_id)?.title;
            host.append(E("span","",`下次发送通读全文 · ${title || "所选原件"} · 原件 ${v.fullReading.version.slice(0,10)}`),
                button("取消通读",()=>{v.fullReading=null;paintPdfShortcut(v);},"ch-text-button"));
        }else if(v.paperIds.length===1){
            const paper=v.material?.papers.find(p=>p.paper_id===v.paperIds[0]);
            if(paper)host.append(paper.has_uploaded_pdf
                ? button("打开原文",()=>openOriginal(v,paper.paper_id),"ch-text-button")
                : E("span","","尚无 PDF，可上传或关联"));
        }
        host.hidden=!host.childNodes.length;
    }
    function showOriginal(v,show){
        v.r.directionSource.hidden=true;
        v.r.panelTitle.textContent='研究材料';
        const shell=v.root.querySelector(".ch-shell");
        if(show!==v.r.panel.classList.contains("ch-pdf-active")){
            shell.classList.remove("reading-wide","pdf-wide");
            v.r.panelWide.textContent="扩大阅读";
        }
        v.r.pdfHost.hidden=!show;
        v.r.materialScroll.hidden=show;
        v.r.materialTabs.hidden=show;
        v.r.panel.classList.toggle("ch-pdf-active",show);
    }
    async function openOriginal(v,id,source=null){
        if(current(v))clearDirectionSource(v);
        const paper=v.material?.papers.find(p=>p.paper_id===id);
        if((!paper && !source) || !current(v))return;
        const old=v.pdfViewer, required=source?.pdf_version || source?.binding?.pdf_version;
        const reuse=old?.id===id && old.ready && (!required || required===old.version);
        if(!reuse)old?.controller.abort();
        const state=reuse ? old : {id,controller:new AbortController()};
        v.pdfViewer=state;
        v.materialOpenRead=(v.materialOpenRead||0)+1;
        v.r.panel.removeAttribute("aria-busy");
        panel(v,true,{refresh:false});
        showOriginal(v,true);
        v.r.pdfTitle.textContent=source?.title || paper?.title || "回答引用的原件";
        v.r.pdfQuote.replaceChildren();
        // A version-bound recommendation opens an original, without implying
        // that the conversation has ever quoted or read it.
        const hasQuote=!!source?.quote;
        v.r.pdfQuote.hidden=!hasQuote;
        v.r.pdfQuote.open=false;
        if(hasQuote)v.r.pdfQuote.append(E("summary","",`回答生成时的文字片段 · ${readingLocation(source)}`),
            paperText(v,source.quote,source.binding));
        if(reuse){if(source?.page)state.ready.go(source.page);return;}
        v.r.pdfBody.replaceChildren(E("p","muted","正在读取本项目的 PDF 原件…"));
        v.r.pdfRead.disabled=true;
        const signal=state.controller.signal;
        try{
            const url=BASE+`/api/projects/${encodeURIComponent(v.pid)}/papers/${encodeURIComponent(id)}/pdf/preview`
                +(required?"?version="+encodeURIComponent(required):"");
            const response=await fetch(url,{signal});
            if(!response.ok){
                const error=await response.json().catch(()=>null);
                throw new Error(error?.detail || "无法打开原件，可查看本轮文字快照。");
            }
            state.version=response.headers.get("X-PDF-Version");
            const bytes=new Uint8Array(await response.arrayBuffer());
            const viewer=await import("/static/pdf-panel.mjs");
            if(signal.aborted || !current(v))return;
            const key="sra.ch.pdf."+scope(v.pid,v.cid)+":"+id+":"+state.version;
            state.ready=await viewer.openPdf(v.r.pdfBody,bytes,source?.page || store.get(key,1),
                page=>store.set(key,page),signal);
            if(!signal.aborted)v.r.pdfRead.disabled=!v.writable;
        }catch(e){
            if(signal.aborted || !current(v))return;
            v.r.pdfBody.replaceChildren(E("p","ch-warning",e.message));
            if(hasQuote)v.r.pdfQuote.open=true;
        }
    }
    async function openMaterial(v,kind,id,version=null,readingSource=null){
        if(!current(v))return;
        if(kind==='papers')clearDirectionSource(v);
        if(kind==="papers" && readingSource?.page && readingSource.binding?.pdf_version){
            return openOriginal(v,id,readingSource);
        }
        showOriginal(v,false);
        const ticket=v.materialOpenRead=(v.materialOpenRead||0)+1;
        try{
        if(kind==='proposal'||kind==='plan')v.r.materialBody.querySelectorAll('.ch-plan-review').forEach(n=>n.open=false);
        panel(v,true,{refresh:false});v.r.panel.setAttribute('aria-busy','true');await refreshMaterials(v);
        if(!current(v)||ticket!==v.materialOpenRead||v.r.panel.hidden)return;
        const savedId=kind==="proposal" ? v.suggestions.find(s=>s.suggestion_id===id)?.applied_item_id : null;
        const suggestion=kind==='proposal'?v.suggestions.find(s=>s.suggestion_id===id):null;
        selectMaterialTab(v,['plan','record'].includes(kind)||kind==='proposal'&&suggestion?.kind==='plan'?'plans':['papers','report'].includes(kind)?'papers':'overview');
        if(kind==='report'){await loadMaterialReports(v,{id,version});return;}
        if(kind==='record'){
            const item=v.material.workspace.items.find(i=>i.item_id===id&&i.kind==='plan');if(!item)throw new Error('所选方案不存在或不属于当前项目');
            let target=v.r.materialBody.querySelector(`[data-plan-id="${CSS.escape(id)}"]`);if(target){target.closest('[data-material-kind="history"]')?.setAttribute('open','');target.open=true;target.scrollIntoView({block:'start'});}return;
        }
        if(savedId && v.material?.workflow?.flow?.plan?.item_id===savedId)kind="plan";
        const selector=kind==="proposal" ? `[data-suggestion-id="${CSS.escape(id)}"]` : kind==='question' && id ? `[data-question-record="${CSS.escape(id)}"]` : `[data-material-kind="${kind}"]`;
        let target=v.r.materialBody.querySelector(selector);
        if(!target && savedId){target=v.r.materialBody.querySelector(`[data-plan-id="${CSS.escape(savedId)}"]`);target?.closest('[data-material-kind="history"]')?.setAttribute('open','');}
        if(target){
            if(target.tagName==="DETAILS")target.open=true;
            target.querySelectorAll('.ch-plan-review').forEach(d=>d.open=true);
            if(kind==="papers"){
                const paper=id ? target.querySelector(`[data-paper-id="${CSS.escape(id)}"]`) : target.querySelector('.ch-paper-card');
                if(paper){
                    paper.open=true;target=paper;
                    if(readingSource && readingSource.paper_id===id){
                        v.r.materialBody.querySelector('.ch-located-quote')?.remove();
                        const located=E('section','ch-located-quote');
                        located.dataset.excerptId=readingSource.excerpt_id || '';
                        located.append(E('strong','',readingSource.historical?'回答生成时的原文':'本轮引用的原文'),
                            E('p','muted small',readingLocation(readingSource)),paperText(v,readingSource.quote,readingSource.binding),
                            E('p','muted small',readingSource.page?'已保留文字快照。此历史引用没有原件版本记录。':'此引用没有物理页码，无法定位 PDF 原页。'));
                        if(v.material.papers.find(p=>p.paper_id===id)?.has_uploaded_pdf){
                            const pdf=E('a','ch-citation','下载上传的 PDF');
                            pdf.href=BASE+`/api/projects/${encodeURIComponent(v.pid)}/papers/${encodeURIComponent(id)}/pdf`;
                            pdf.setAttribute('download','');
                            located.append(pdf);
                        }
                        paper.querySelector('summary').after(located);target=located;
                    }
                }else if(id)notice(v,'这篇论文已不在当前资料中，可在原回复查看生成时的引文。');
            }
            target.scrollIntoView({block:"start"});target.tabIndex=-1;target.focus({preventScroll:true});
        }
        }catch(e){if(e.name!=="AbortError"&&ticket===v.materialOpenRead)fail(v,e);}finally{if(current(v)&&ticket===v.materialOpenRead)v.r.panel.removeAttribute('aria-busy');}
    }
    /* ---- 第五步：对话驱动的检索任务卡片 ---- */
    function registerTask(v,view){
        if(!view || !view.task_id)return;
        v.tasks[view.task_id]={...v.tasks[view.task_id],...view};
        paintTasks(v);
        pollTask(v,view.task_id);
    }
    async function pollTask(v,taskId){
        if(!current(v) || !v.tasks[taskId])return;
        const state=v.tasks[taskId];
        if(["completed","partial","failed","interrupted","cancelled"].includes(state.status)){
            if(!state._settled){state._settled=true;paintTasks(v);await newMessages(v).catch(()=>{});await refreshMaterials(v).catch(()=>{});}
            return;
        }
        try{
            const data=await request(path(v,`/research-tasks/${encodeURIComponent(taskId)}`),{signal:v.reads.signal});
            if(!current(v))return;
            v.tasks[taskId]={...state,...data};
            paintTasks(v);
            v.taskTimer=setTimeout(()=>pollTask(v,taskId),1500);
        }catch(e){if(!current(v) || e.name==="AbortError")return;v.tasks[taskId]={...state,status:"unknown",error:e.message};paintTasks(v);}
    }
    function paintTasks(v){
        if(!current(v) || !v.r.taskBox)return;
        const box=v.r.taskBox, top=v.r.messages.scrollTop, near=v.r.messages.scrollHeight-top-v.r.messages.clientHeight<85;
        const previous=v.taskDisplay || new Map();v.r.messages.querySelectorAll('.ch-task-card').forEach(n=>previous.set(n.dataset.taskId,{open:n.open,details:n.querySelector('.ch-task-diagnostics')?.open,source:n.querySelector('.ch-task-detail')?.open}));v.taskDisplay=previous;
        v.r.messages.querySelectorAll('.ch-task-card').forEach(n=>n.remove());
        box.replaceChildren();
        const tasks=Object.values(v.tasks).sort((a,b)=>(a.created_at||"").localeCompare(b.created_at||""));
        const failLabel={local_calls_disabled:"当前入口未启用真实文献访问，请检查启动配置",proxy_error:"代理连接失败",timeout:"来源超时",rate_limited:"限流，请等待后重试",authentication:"认证失败",access_denied:"来源拒绝访问",parse_error:"来源内容无法解析",budget_exhausted:"本次调用上限已达到",auth_or_blocked:"认证或拦截",network:"网络不可达",unknown:"未知错误"};
        for(const t of tasks){
            const card=E("details","ch-task-card");card.dataset.taskId=t.task_id;
            card.open=previous.get(t.task_id)?.open ?? ["running","queued"].includes(t.status);
            const failed=t.failed_sources?.length ? ` · 失败来源：${t.failed_sources.join("、")}` : "";
            card.append(E("summary","",`文献检索：${t.topic} · ${t.status_label}${failed}`));
            const body=E("details","ch-task-body ch-task-diagnostics");body.open=previous.get(t.task_id)?.details || false;body.append(E('summary','','范围、来源与调用详情'));
            if(t.degraded_sources?.length)body.append(E("p","ch-warning small","部分资料无法解析，已保留可读结果："+t.degraded_sources.join("、")));
            if(t.error)body.append(E("p","ch-warning",t.error));
            // 降级必须可见：规划/筛选/整理任何环节未由模型完成时明确标注。
            for(const note of [t.planning_note,t.ranking_note,t.synthesis_note].filter(Boolean))
                body.append(E("p","ch-warning small","降级说明："+note));
            body.append(E("p","muted small",`查询（${t.queries?.length || 0}/${t.limits?.max_queries || 3}）：${(t.queries||[]).map(q=>q.query).join("；") || "规划中…"}`));
            const included=t.included_count ?? t.candidates_count ?? 0, excluded=t.excluded_count ?? 0;
            body.append(E("p","muted small",`当前步骤：${({planning:"规划查询",searching:"检索来源",ranking:"去重与筛选",saving:"保存材料",synthesizing:"整理研究现状",delivering:"交付结果",done:"已结束"})[t.stage] || t.stage} · 候选 ${t.candidates_count ?? 0} 条（纳入整理 ${included}、标记不相关 ${excluded}）· 已入库 ${t.saved_papers_count ?? 0} 条。候选为去重合并后的任务级总数（上限 ${t.limits?.max_candidates || 20}），非每条查询各自的上限`));
            for(const ex of (t.excluded||[]).slice(0,3))
                body.append(E("p","ch-warning small","未纳入整理："+ex.title+"（"+ex.relevance_reason+"）"));
            const calls=(t.source_calls||[]);
            if(t.report?.coverage)body.append(E("p","muted small",t.report.summary));
            if(calls.length){const detail=E("details","ch-task-detail");detail.append(E("summary","","来源执行明细（已折叠）"));
                for(const c of calls){const line=E("p","small",`${c.source} · ${c.query} · ${({ok:"成功",zero:"成功但无结果",error:"调用失败"})[c.status] || c.status}${c.error_class ? "（"+(failLabel[c.error_class]||c.error_class)+"）" : ""}${c.error ? "（"+c.error.slice(0,80)+"）" : ""}`);if(c.status==="error")line.className="small ch-warning";detail.append(line);}
                body.append(detail);}
            if(t.report?.gaps?.length){for(const gap of t.report.gaps.slice(0,3))body.append(E("p","ch-warning small","缺口："+gap));}
            const versions=(t.report_versions||[]);
            if(versions.length)body.append(E("p","muted small",`报告版本：${versions.map(x=>"v"+x.version+(x.resume?"（补跑）":"")).join("、")}（当前 v${t.current_version||versions[versions.length-1].version}）`));
            const controls=E("div","ch-task-controls");
            controls.append(button('查看检索审计',()=>{card.open=true;body.open=true;body.querySelector('.ch-task-detail')?.setAttribute('open','');},'ch-text-button'));
            if(["queued","running"].includes(t.status))controls.append(button("取消检索",()=>cancelTask(v,t.task_id),"btn btn-secondary btn-sm"));
            if(t.status==="partial")controls.append(button("补跑失败来源",()=>retryTask(v,t.task_id,false,true),"btn btn-secondary btn-sm"));
            if(["failed","interrupted","cancelled"].includes(t.status))controls.append(button("重试",()=>retryTask(v,t.task_id),"btn btn-secondary btn-sm"));
            if(t.saved_paper_ids?.length)controls.append(button("查看已入库文献",()=>openMaterial(v,'papers',t.saved_paper_ids[0]),"ch-text-button"));
            if(["completed","partial"].includes(t.status))controls.append(button('打开整理报告',()=>openMaterial(v,'report',t.task_id),'ch-text-button'));
            if(["completed","partial"].includes(t.status))controls.append(button("下载整理报告",()=>{window.open(BASE+`/api/projects/${encodeURIComponent(v.pid)}/research-tasks/${encodeURIComponent(t.task_id)}/export`,"_blank");},"ch-text-button"));
            for(const ver of versions.slice(0,-1))controls.append(button(`下载 v${ver.version}`,()=>{window.open(BASE+`/api/projects/${encodeURIComponent(v.pid)}/research-tasks/${encodeURIComponent(t.task_id)}/export?version=${ver.version}`,"_blank");},"ch-text-button"));
            body.append(E("p","muted small","候选、入库和纳入综合含义不同；正式问题和方案仍需你确认。"));
            const compact=E('p','ch-task-compact',t.cancel_note || (['completed','partial'].includes(t.status)?`已保存 ${t.saved_papers_count ?? 0} 篇资料；纳入 ${t.included_count ?? 0}，筛选排除 ${t.excluded_count ?? 0}。`:t.status==='failed'?'整理未完成；已保存资料保留，可查看原因后重试。':({planning:'正在规划查询',searching:'正在请求文献来源',ranking:'正在筛选候选',saving:'正在保存资料',synthesizing:'正在整理研究现状',delivering:'正在保存报告'})[t.stage] || t.status_label));
            card.append(compact,controls,body);
            const user=v.r.messages.querySelector(`[data-request-id="${CSS.escape(t.request_id || '')}"]`);
            // Completed tasks must remain discoverable even when their original
            // user message is outside the currently loaded history page.
            if(user)user.after(card);else box.append(card);
            if(previous.get(t.task_id)?.source)card.querySelectorAll('.ch-task-detail').forEach(n=>n.open=true);
        }
        box.hidden=!box.children.length;if(box.children.length)v.r.messages.append(box);
        v.r.messages.scrollTop=near ? v.r.messages.scrollHeight : top;
    }
    async function cancelTask(v,taskId){
        try{const data=await request(path(v,`/research-tasks/${encodeURIComponent(taskId)}/cancel`),{method:"POST"});if(!current(v))return;v.tasks[taskId]={...v.tasks[taskId],...data};paintTasks(v);notice(v,data.cancel_note || "已请求取消。");}
        catch(e){if(current(v))fail(v,e);}
    }
    async function retryTask(v,taskId,reSearch=false,resume=false){
        try{const data=await request(path(v,`/research-tasks/${encodeURIComponent(taskId)}/retry`),{method:"POST",body:{re_search:reSearch,resume:resume}});if(!current(v))return;v.tasks[taskId]={...v.tasks[taskId],...data,_settled:false};paintTasks(v);pollTask(v,taskId);}
        catch(e){if(current(v))fail(v,e);}
    }
    function startFromCard(v,message,action,origin){
        if(!g.cap?.research_search){notice(v,"当前后端尚未接入检索能力，卡片不可用。");return;}
        const dialog=E("dialog","ch-search-scope");dialog.setAttribute("aria-label","确认检索范围");
        const close=()=>{dialog.close();dialog.remove();if(current(v))(origin?.isConnected ? origin : v.r.panel.hidden ? v.r.panelToggle : v.r.panelClose).focus({preventScroll:true});};
        const topic=E("input");topic.value=action.topic || "";topic.maxLength=200;topic.setAttribute("aria-label","检索主题");
        const yf=E("input");yf.type="number";yf.value=action.year_from || "";yf.placeholder="如 2020";yf.setAttribute("aria-label","起始年份");
        const yt=E("input");yt.type="number";yt.value=action.year_to || "";yt.placeholder="如 2026";yt.setAttribute("aria-label","结束年份");
        const build=()=>{dialog.replaceChildren(
            E("h3","","开始文献检索"),
            E("p","muted small","将执行有界检索，可能产生调用费用。最多 3 条查询、每条至多 2 个来源、去重后至多 20 条候选。完成后在原会话交付整理结果。"),
            E("label","","检索主题"),topic,
            E("div","ch-scope-years"),
            E("p","muted small","未限定的内容将保持未限定；不会替你添加额外约束。"),
            E("div","ch-task-controls"),
            button("开始检索",async()=>{
                const t=topic.value.trim();
                if(!current(v))return;
                if(!t){notice(v,"请填写检索主题。");return;}
                close();
                await submitTask(v,{content:message.content || t,topic:t,year_from:yf.value ? Number(yf.value) : null,year_to:yt.value ? Number(yt.value) : null,card_message_id:message.message_id,card_action_id:action.action_id,request_id:"task-"+uid()});
            },"btn"),
            button("取消",close,"btn btn-secondary"));
            dialog.querySelector(".ch-scope-years").append(E("label","","起始年份（可选）"),yf,E("label","","结束年份（可选）"),yt);
        };
        build();
        dialog.addEventListener("cancel",e=>{e.preventDefault();close();},{once:true});
        v.root.append(dialog);dialog.showModal();topic.focus();
    }
    async function submitTask(v,body){
        const key='sra.ch.task-pending.'+scope(v.pid,v.cid),prior=store.get(key);
        const identity=value=>JSON.stringify(Object.fromEntries(Object.entries(value).filter(([k])=>k!=='request_id')));
        if(prior && identity(prior)===identity(body))body=prior;
        store.set(key,body);
        try{
            const result=await request(path(v,"/research-tasks"),{method:"POST",body});
            store.remove(key);
            if(!current(v))return;
            registerTask(v,result.task);
            await refreshMaterials(v).catch(()=>{});
        }catch(e){if(current(v))fail(v,e);}
    }
    // ---- 对话页内嵌模型切换 ----
    //
    // 模型选择只有一个真相来源：localStorage['sra.selectedModel']。设置抽屉
    // （credits.js）和这里的圆角按钮读写同一个键，互相靠 sra-model-changed
    // 事件同步，谁也不会覆盖谁的选择。
    const MODEL_KEY='sra.selectedModel';
    const MODEL_TIER_ORDER=['flagship','balanced','fast'];
    // 「自动」的取值，与后端 tokendance_catalog.AUTO_MODEL_ID 一致
    const AUTO_MODEL_ID='auto';
    let modelCatalog=null;   // {models,default,tiers,available}
    let modelCatalogPromise=null;

    // 没存过值 = 还没选过，此时按「自动」显示。
    // 不能回落到默认模型名：设置抽屉里新用户勾的是「自动」，
    // 两处显示的必须是同一个状态，否则用户会以为选择没生效。
    function selectedModelId(){return localStorage.getItem(MODEL_KEY) || AUTO_MODEL_ID;}

    function loadModelCatalog(){
        if(modelCatalog)return Promise.resolve(modelCatalog);
        if(modelCatalogPromise)return modelCatalogPromise;
        modelCatalogPromise=fetch('/api/models',{cache:'no-store'})
            .then(r=>r.ok?r.json():null)
            .then(d=>{if(d&&Array.isArray(d.models))modelCatalog=d;return modelCatalog;})
            .catch(()=>null);
        return modelCatalogPromise;
    }

    // 按钮上只显示模型名。单价放到展开后的菜单里——收起来时塞一长串
    // 「x 点 / 1K token」会把输入条挤得很难看，手机上尤其糟。
    function paintModelButton(v){
        const r=v.r; if(!r.modelLabel)return;
        const id=selectedModelId();
        // 自动不是一个真实模型：它不在 models 列表里，必须单独认。
        // 漏掉这条的话按钮会显示「默认模型」，而菜单里「自动」是勾选的，
        // 两处对不上会让人怀疑选择没生效。
        if(id===AUTO_MODEL_ID){
            r.modelLabel.textContent=(modelCatalog&&modelCatalog.auto&&modelCatalog.auto.label)||'自动';
            r.model.dataset.tier='auto';
            return;
        }
        const list=modelCatalog?.models || [];
        const hit=list.find(m=>m.id===id) || list.find(m=>m.is_default) || null;
        r.modelLabel.textContent=hit ? hit.label : (id || '默认模型');
        // 档位只用于小圆点配色，让人一眼分辨快/贵
        const tier=hit ? hit.tier : '';
        r.model.dataset.tier=MODEL_TIER_ORDER.includes(tier) ? tier : '';
    }

    function renderModelMenu(v){
        const r=v.r, menu=r.modelMenu;
        menu.innerHTML='';
        if(!modelCatalog || !modelCatalog.available){
            const note=E('p','ch-model-empty',modelCatalog ? '站点还没有配置模型凭据。' : '模型清单加载失败，请稍后重试。');
            menu.append(note);
            return;
        }
        const current=selectedModelId();

        // 「自动」置顶。它必须和下面的具体模型视觉上分开——否则用户会以为
        // 系统里真有个叫「自动」的模型，看到下方单价跟它对不上会疑惑。
        const autoMeta=(modelCatalog&&modelCatalog.auto)||{};
        const autoRow=E('button','ch-model-row ch-model-row-auto');
        autoRow.type='button';
        autoRow.setAttribute('role','option');
        autoRow.setAttribute('aria-selected',String(current==='auto'));
        const autoDot=E('span','ch-model-row-dot');autoDot.dataset.tier='auto';
        const autoText=E('span','ch-model-row-auto-text');
        autoText.append(E('span','ch-model-row-name',autoMeta.label||'自动'));
        autoText.append(E('span','ch-model-row-auto-note',autoMeta.note||'基于任务调用最适配模型'));
        autoRow.append(autoDot,autoText);
        autoRow.onclick=()=>{chooseModel(v,AUTO_MODEL_ID);};
        menu.append(autoRow);
        menu.append(E('div','ch-model-divider'));

        const byTier=new Map();
        modelCatalog.models.forEach(m=>{
            if(!byTier.has(m.tier))byTier.set(m.tier,[]);
            byTier.get(m.tier).push(m);
        });
        MODEL_TIER_ORDER.forEach(tier=>{
            const rows=byTier.get(tier);
            if(!rows)return;
            const group=E('div','ch-model-group');
            group.append(E('div','ch-model-group-title',rows[0].tier_label || tier));
            rows.forEach(m=>{
                const row=E('button','ch-model-row');
                row.type='button';
                row.setAttribute('role','option');
                const picked=current ? current===m.id : m.is_default;
                row.setAttribute('aria-selected',String(!!picked));
                const dot=E('span','ch-model-row-dot');dot.dataset.tier=m.tier;
                const name=E('span','ch-model-row-name',m.label);
                if(m.is_default)name.append(E('span','ch-model-row-tag','默认'));
                // 单价必须显示：光看「快速/旗舰」会误判（有些预览版比旗舰还贵）
                // 单位用「1K token」：小字号下中文「千」容易被看成「干」。
                const price=E('span','ch-model-row-price',`${m.credits_per_k} 点 / 1K token`);
                row.append(dot,name,price);
                row.onclick=()=>{chooseModel(v,m.id);};
                group.append(row);
            });
            menu.append(group);
        });
    }

    function chooseModel(v,id){
        if(selectedModelId()===id){closeModelMenu(v);return;}
        localStorage.setItem(MODEL_KEY,id);
        paintModelButton(v);
        // credits.js 的抽屉单选靠这个事件同步；它自己不会再派发回来
        window.dispatchEvent(new CustomEvent('sra-model-changed',{detail:id}));
        closeModelMenu(v);
    }

    function openModelMenu(v){
        const r=v.r;
        if(!r.modelMenu)return;
        renderModelMenu(v);
        r.modelMenu.hidden=false;
        r.modelBtn.setAttribute('aria-expanded','true');
        const first=r.modelMenu.querySelector('[aria-selected="true"]') || r.modelMenu.querySelector('.ch-model-row');
        first && first.focus({preventScroll:true});
    }

    function closeModelMenu(v){
        const r=v.r;
        if(!r.modelMenu || r.modelMenu.hidden)return;
        r.modelMenu.hidden=true;
        r.modelBtn.setAttribute('aria-expanded','false');
    }

    function bindModelPicker(v){
        const r=v.r;
        if(!r.modelBtn || !r.modelMenu)return;
        paintModelButton(v);
        loadModelCatalog().then(()=>{if(g.v===v){paintModelButton(v);if(!r.modelMenu.hidden)renderModelMenu(v);}});
        r.modelBtn.onclick=e=>{
            e.stopPropagation();
            r.modelMenu.hidden ? openModelMenu(v) : closeModelMenu(v);
        };
        // 点面板外的任何地方都收起，但点菜单内部不算
        r.modelMenu.addEventListener('click',e=>e.stopPropagation());
        document.addEventListener('click',()=>closeModelMenu(v));
        // 键盘：Esc 收起并把焦点还给按钮，上下键在选项间移动
        r.modelMenu.addEventListener('keydown',e=>{
            if(e.key==='Escape'){e.preventDefault();closeModelMenu(v);r.modelBtn.focus();return;}
            if(e.key!=='ArrowDown' && e.key!=='ArrowUp')return;
            e.preventDefault();
            const rows=[...r.modelMenu.querySelectorAll('.ch-model-row')];
            const at=rows.indexOf(document.activeElement);
            const next=e.key==='ArrowDown' ? Math.min(at+1,rows.length-1) : Math.max(at-1,0);
            rows[next]?.focus();
        });
        // 设置抽屉里换模型时同步按钮文字
        window.addEventListener('sra-model-changed',()=>paintModelButton(v));
    }

    function leave(){closePopups();if(g.v){clearTimeout(g.v.timer);clearTimeout(g.v.taskTimer);g.v.reads.abort();g.v.pdfViewer?.controller.abort();g.v=null;}}

    function mount(host,{projectId,conversationId}){
        const root=E("section","conversation-home");root.setAttribute("aria-label","中央科研对话");
        root.innerHTML=`<div class="ch-shell"><div class="ch-center">
          <header class="ch-heading"><div><div class="ch-project-line"><button type="button" class="ch-text-button" data-ref="project" aria-label="查看所属项目">开始新研究</button></div><h1 data-ref="title" tabindex="0">新对话</h1><div class="ch-progress-status" role="status"><p data-ref="progress"></p><p data-ref="formalProgress"></p></div></div><div class="ch-heading-actions"><button class="btn btn-secondary" type="button" data-ref="panelToggle" aria-expanded="false">查看研究进展</button><details class="ch-title-menu"><summary aria-label="项目与对话操作">⋯</summary><div><button type="button" data-ref="renameProject" class="ch-text-button" hidden>修改项目名</button><button type="button" data-ref="deleteProject" class="ch-text-button" hidden>删除项目</button><button class="ch-text-button" type="button" data-ref="rename" hidden>重命名对话</button><button class="ch-text-button" type="button" data-ref="identity">查看与复制项目编号</button><button type="button" data-ref="relationship" class="ch-text-button">项目与对话有什么不同？</button><small data-ref="fullName" hidden></small></div></details></div></header>
          <div data-ref="welcome" class="ch-welcome"></div>
          <div class="ch-history-tools"><button type="button" class="ch-text-button" data-ref="earlier" hidden>加载更早消息</button><button type="button" class="ch-text-button" data-ref="latest" hidden>查看最新消息 ↓</button><span data-ref="loading" role="status">正在核对会话能力…</span></div>
          <div class="ch-messages" data-ref="messages" role="log" aria-label="当前会话消息" aria-live="polite" tabindex="0"></div>
          <form data-ref="form" class="ch-compose"><div class="ch-error" data-ref="error" role="status" hidden></div><div class="ch-composer"><label class="rg-sr-only" for="ch-input">向科研指导提问</label><textarea id="ch-input" data-ref="input" rows="1" maxlength="6000" placeholder="说说你的研究兴趣、已有想法，或当前遇到的问题…（Enter 发送，Shift+Enter 换行）"></textarea><div class="ch-compose-footer"><div class="ch-compose-tools"><div class="ch-model" data-ref="model"><button type="button" class="ch-model-btn" data-ref="modelBtn" aria-haspopup="listbox" aria-expanded="false" aria-label="选择模型"><span class="ch-model-dot" aria-hidden="true"></span><span class="ch-model-label" data-ref="modelLabel">默认模型</span><svg class="ch-model-caret" viewBox="0 0 10 6" aria-hidden="true"><path d="M1 1l4 4 4-4" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg></button><div class="ch-model-menu" data-ref="modelMenu" role="listbox" aria-label="选择模型" hidden></div></div><button type="button" class="ch-text-button" data-ref="import" title="导入／查看论文">＋ 资料</button><details class="ch-settings"><summary>讨论设置</summary><div class="ch-settings-grid"><label><span data-ref="belongsLabel">首次发送后归入</span><select data-ref="belongs" aria-label="对话归属"><option value="">＋ 开始新研究</option></select></label><label data-ref="domainWrap">研究领域<select data-ref="domain" aria-label="研究领域"><option value="">尚未确定 · 请确认</option></select></label><label>指导方式<select data-ref="mode" aria-label="指导方式"><option value="beginner">带我入门</option><option value="direct">直接处理问题</option><option value="case" disabled>教学设置（案例内固定）</option></select></label><label data-ref="entryStageLabel">讨论起点<select data-ref="stage" aria-label="讨论起点"><option value="orientation">明确条件</option><option value="literature">了解研究现状</option><option value="question">研究问题</option><option value="design">研究方法</option></select></label><label class="ch-goal">讨论目标<input data-ref="goal" aria-label="讨论目标" maxlength="2000" placeholder="例如：明确研究问题的范围" /></label><p class="muted small">设置不改变正式研究主线。新研究的领域需由你确认。</p><button type="button" class="btn btn-secondary" data-ref="saveSettings">保存讨论设置</button></div></details></div><span data-ref="composeScope" class="ch-compose-scope"></span><button type="submit" class="ch-send" data-ref="send" disabled aria-label="发送"><svg class="ch-send-icon" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 13V3M3.5 7.5L8 3l4.5 4.5" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg></button></div></div></form>
        </div><aside data-ref="panel" class="ch-material-panel" aria-label="当前项目研究材料" hidden><div class="ch-panel-header"><h2>研究材料</h2><button type="button" data-ref="panelWide" class="btn btn-secondary">扩大阅读</button><button type="button" data-ref="panelClose" class="btn btn-secondary">返回对话</button><div class="ch-material-tabs" data-ref="materialTabs" role="tablist" aria-label="研究材料分类"></div></div><div class="ch-material-scroll" data-ref="materialScroll" tabindex="0"><div data-ref="researchSummary" class="ch-overview" data-material-group="overview"><h3>研究概况</h3><p data-ref="confirmedQuestion"></p><p data-ref="confirmedBrief"></p><p data-ref="summaryHint"></p><button type="button" class="ch-text-button" data-ref="pendingItems">查看待确认事项</button></div><div data-ref="materialBody"></div><button type="button" class="ch-text-button" data-ref="refresh">刷新材料与草案</button></div></aside></div>`;
        const actions=root.querySelector('.ch-heading-actions');
        const onboarding=E('section','ch-onboarding');onboarding.dataset.ref='onboarding';
        onboarding.setAttribute('aria-label','开始探索研究方向');
        const openingPrompt=E('p','ch-opening-prompt');openingPrompt.dataset.ref='openingPrompt';
        openingPrompt.setAttribute('role','status');openingPrompt.hidden=true;
        const openingChoices=E('div','ch-opening-choices');
        openingChoices.append(button('我只有专业，还没想好方向',()=>chooseOpening(g.v,'major')),
                              button('我已经有一点兴趣',()=>chooseOpening(g.v,'interest')));
        onboarding.append(E('p','ch-source-intro','查论文出处 · 看研究团队 · 找官方榜题'),
                          E('p','','说说你的专业，或一个好奇的问题。选定问题后再查找，浏览目录不会联网。'),
                          openingChoices,openingPrompt);
        // 入门引导块要挂在「一体化输入条」的外面，不能插到 textarea 之前。
        // textarea 现在住在 .ch-composer 里（那个带圆角边框的容器），
        // 往它前面插等于把引导文案塞进输入框的边框内部——视觉上像是输入区
        // 自带了三大段说明文字，与「收紧成一个圆角条」的设计正好相反。
        // 挂到 .ch-composer 之前，两块并排在外层 .ch-compose 里。
        root.querySelector('.ch-composer').before(onboarding);
        const pdfShortcut=E("div","ch-pdf-shortcut");pdfShortcut.dataset.ref="pdfShortcut";pdfShortcut.hidden=true;
        // 同上：PDF 快捷入口要贴在输入条外面。插在 .ch-compose-footer 之前
        // 会让它落进 .ch-composer 的边框内部，和引导块是同一类错误。
        root.querySelector(".ch-composer").before(pdfShortcut);
        const pdfHost=E("section","ch-pdf-host");pdfHost.dataset.ref="pdfHost";pdfHost.hidden=true;
        pdfHost.innerHTML='<h3 data-ref="pdfTitle"></h3><div class="ch-pdf-actions"><button type="button" class="ch-text-button" data-ref="pdfRead" disabled>通读这篇论文</button><button type="button" class="ch-text-button" data-ref="pdfMaterials">选择其他论文</button></div><details data-ref="pdfQuote" class="ch-pdf-quote" hidden></details><div data-ref="pdfBody" class="ch-pdf-body"></div>';
        root.querySelector(".ch-material-panel").append(pdfHost);
        const directionSource=E('section','ch-direction-source');directionSource.dataset.ref='directionSource';
        directionSource.hidden=true;directionSource.setAttribute('aria-label','作者与论文来源');
        const materialPanel=root.querySelector('.ch-material-panel');
        materialPanel.querySelector('h2').dataset.ref='panelTitle';materialPanel.append(directionSource);
        root.querySelector('.ch-welcome').append($('ch-home-introduction').content.cloneNode(true));
        root.querySelector('.ch-welcome p').after(E('p','ch-first-send-note','可以直接输入、先添加论文，或选择已有项目。明确发送后才建立项目或新会话。'));
        const belongsNote=E('p','muted small');belongsNote.dataset.ref='belongsNote';root.querySelector('.ch-settings-grid').append(belongsNote);
        root.querySelector('[data-home-action="upload"]').onclick=()=>g.v?.r.import.click();
        root.querySelector('[data-home-action="projects"]').onclick=()=>g.app.navigate({page:'create'});
        const planTools=E("details","ch-plan-tools");planTools.dataset.ref="planTools";planTools.hidden=true;
        planTools.innerHTML='<summary>方案生成与审阅</summary><label>研究问题<select data-ref="planQuestion" aria-label="方案关联问题"></select></label><label>研究方法<select data-ref="planMethod" aria-label="方案研究方法"><option value="">尚未确定（先澄清）</option><option value="computational">计算研究</option><option value="theoretical">理论研究</option><option value="experimental">实验研究设计（仅规划）</option></select></label><p class="muted small">领域不决定方法。此处只准备可编辑请求，发送后才生成草案，不执行实验。</p><button type="button" class="btn btn-secondary" data-ref="preparePlan">准备生成方案请求</button><button type="button" class="ch-text-button" data-ref="closePlan">收起方案请求设置</button>';
        root.querySelector('.ch-settings').after(planTools);
        const pendingPlan=E('div','ch-pending-plan');pendingPlan.dataset.ref='pendingPlan';pendingPlan.hidden=true;
        const pendingPlanText=E('span','','下一次发送将请求方法草案。');
        const cancelPlan=button('取消方案设置',null,'ch-text-button');cancelPlan.dataset.ref='cancelPlan';
        pendingPlan.append(pendingPlanText,cancelPlan);root.querySelector('.ch-compose-footer').before(pendingPlan);
        const planEligibility=E('p','muted small');planEligibility.dataset.ref='planEligibility';planTools.querySelector('[data-ref="preparePlan"]').before(planEligibility);
        planTools.addEventListener('toggle',()=>{if(planTools.open)root.querySelector('.ch-settings').open=false;});
        root.querySelector('.ch-settings').addEventListener('toggle',e=>{if(e.target.open)planTools.open=false;});
        const continueHint=E("p","ch-continue-hint");continueHint.dataset.ref="continueHint";continueHint.hidden=true;root.querySelector('.ch-history-tools').before(continueHint);
        const researchRoute=E('section','ch-research-route');researchRoute.dataset.ref='researchRoute';researchRoute.hidden=true;researchRoute.setAttribute('aria-label','选择讨论起点');root.querySelector('[data-ref="entryStageLabel"]').after(researchRoute);
        const intro=E('div','ch-relationship');intro.dataset.ref='relationshipHint';intro.hidden=store.get('sra.ch.relationshipSeen',false);intro.append(E('span','','项目保存共同材料，对话保留一次讨论。'),button('知道了',()=>{intro.hidden=true;store.set('sra.ch.relationshipSeen',true);},'ch-text-button'));root.querySelector('.ch-history-tools').before(intro);
        const downloadToggle=button("下载当前产物",null);downloadToggle.dataset.ref="downloadToggle";downloadToggle.setAttribute("aria-expanded","false");actions.insertBefore(downloadToggle,actions.querySelector('.ch-title-menu'));
        const downloadPanel=E("section","ch-download-panel");downloadPanel.dataset.ref="downloadPanel";downloadPanel.hidden=true;downloadPanel.setAttribute("aria-label","下载当前项目产物");
        const closeDownloads=button("收起下载",()=>{downloadPanel.hidden=true;downloadToggle.setAttribute("aria-expanded","false");downloadToggle.focus();},"ch-text-button");
        const downloadBody=E("div");downloadBody.dataset.ref="downloadBody";downloadPanel.append(closeDownloads,button("刷新产物目录",()=>{if(g.v?.root===root)downloads(g.v);},"ch-text-button"),downloadBody);
        root.querySelector('.ch-heading').after(downloadPanel);
        const summary=E("section","ch-project-summary");summary.dataset.ref="summary";summary.hidden=true;
        const summaryText=E("p","muted");summaryText.dataset.ref="summaryText";
        const projectConversations=E("div","ch-project-conversations");projectConversations.dataset.ref="projectConversations";
        summary.append(E("h2","","继续这个项目"),summaryText,button("在本项目新建对话",()=>{root.querySelector('[data-ref="input"]').focus();}),button("查看文献与资料",()=>openMaterial(g.v,'papers')),projectConversations);
        root.querySelector('.ch-welcome').before(summary);
        const handoff=E('section','ch-project-summary');handoff.dataset.ref='handoff';handoff.hidden=true;root.querySelector('.ch-history-tools').before(handoff);
        const moveButton=button('移动到项目',null,'ch-text-button');moveButton.dataset.ref='move';moveButton.hidden=true;root.querySelector('.ch-title-menu>div').append(moveButton);
        const moveHistory=E('p','ch-move-history');moveHistory.dataset.ref='moveHistory';moveHistory.hidden=true;root.querySelector('.ch-heading').after(moveHistory);
        const backgroundScope=E('details','ch-background-scope');backgroundScope.dataset.ref='backgroundScope';backgroundScope.hidden=true;
        backgroundScope.append(E('summary','','本次讨论的背景与资料范围'),E('p','','本次讨论可参考已保存的项目背景和实际读取的项目材料。'),E('p','small','项目背景是你明确保存的四项信息；已采纳研究问题和正式方案仍引用原记录。入库资料不代表已完整阅读，实际使用范围以本次摘要或片段为准。当前对话的新说法只用于讨论，长期使用请明确编辑保存；不会拼接其他对话的完整正文。'),button('查看项目背景',()=>{if(g.v?.root===root)openMaterial(g.v,'background');},'ch-text-button'));
        root.querySelector('[data-ref=form]').before(backgroundScope);
        const filePending=E('div','ch-file-pending');filePending.dataset.ref='filePending';filePending.setAttribute('role','status');root.querySelector('.ch-compose-footer').before(filePending);
        host.append(root);
        const r=Object.fromEntries([...root.querySelectorAll("[data-ref]")].map(n=>[n.dataset.ref,n]));
        const v=g.v={root,r,inputVersion:0,pid:projectId,cid:conversationId,meta:null,material:null,messages:[],requests:{},paperIds:[],suggestions:[],suggestionOffset:null,before:null,reads:new AbortController(),busy:false,remoteBusy:false,writable:false,accepted:new Set(),tasks:{},taskTimer:null};
        r.move.onclick=()=>openMove(v.pid,v.cid,v.meta?.title||'当前对话');
        window.SRA_TEACHING?.attach({v,E,button,current,request,app:g.app,refreshMessages:()=>pageMessages(v,{replace:true}),refreshMaterials:()=>refreshMaterials(v),repaint:()=>paintMessages(v),openMaterial:(kind,id)=>openMaterial(v,kind,id),adopt:sid=>adopt(v,sid),closeMaterials:()=>panel(v,false),notice,fail});
        const taskBox=E("div","ch-task-box");taskBox.dataset.ref="taskBox";taskBox.hidden=true;taskBox.setAttribute("role","status");taskBox.setAttribute("aria-label","文献检索任务");r.messages.append(taskBox);r.taskBox=taskBox;
        const draft=store.get(draftKey(v),{});v.domainConfirmed=draft.domainConfirmed===true;v.selectedItemId=draft.selectedItemId || null;v.paperIds=Array.isArray(draft.paperIds)?draft.paperIds.filter(id=>typeof id==='string').slice(0,3):[];v.planRequest=draft.planRequest || null;r.planMethod.value=draft.planMethod || "";r.input.value=draft.text || "";setSettings(v,v.cid ? {} : draft.settings || {});v.startPending=!v.cid && !!store.get("sra.ch.start."+scope(v.pid,null));
        const discussionDraft=v.cid && store.get(discussionDraftKey(v));
        if(discussionDraft?.id && Object.hasOwn(discussionLabels,discussionDraft.step))v.pendingDiscussion=discussionDraft;
        r.preparePlan.onclick=()=>preparePlanInput(v,"请为所选研究问题生成一份研究方案，具体要求：",{method:r.planMethod.value || null,question_id:r.planQuestion.value || null});
        r.planMethod.onchange=()=>saveDraft(v);
        r.closePlan.onclick=()=>closePlanTools(v);
        r.cancelPlan.onclick=()=>{v.planRequest=null;saveDraft(v);paintHeader(v);notice(v,'已清除附加的方案设置，文字仍保留。若文字仍要求生成方案，请先修改。');r.input.focus();};
        const resourceHint=E('p','muted small');resourceHint.setAttribute('role','status');
        r.form.append(resourceHint);window.SRA_RESOURCES?.hint(resourceHint);
        r.form.onsubmit=e=>{e.preventDefault();const text=r.input.value.trim();if(v.startPending || v.pending?.awaiting_upload || text || store.get(fileKey(v)) || g.files.has(scope(v.pid,v.cid)))firstSend(v,text || '请根据我提供的论文资料，先帮助我理解研究内容与可讨论的问题；不自动确认问题或生成方案。');};
        // 输入框随内容长高。
        // 先设 auto 再读 scrollHeight 是必须的：不重置的话 scrollHeight 只会
        // 单调增，删字后框缩不回去。读 height 之前的那次赋值会被浏览器
        // 合并成一次重排，不会真的画出一个 auto 高度的中间态。
        const fitInput=()=>{
            r.input.style.height='auto';
            const next=Math.min(r.input.scrollHeight,window.innerWidth<=700?112:170);
            r.input.style.height=next+'px';
        };
        r.input.oninput=()=>{v.inputVersion++;fitInput();saveDraft(v);};fitInput();
        let composing=false;r.input.addEventListener("compositionstart",()=>{composing=true;});r.input.addEventListener("compositionend",()=>{composing=false;});
        // Enter 直接发送，Shift+Enter 换行。
        // 三个必须让路的场景：
        // 1) 输入法组合中（打拼音还没上屏）——keyCode 229 或 composing 标记为真，
        //    这时按 Enter 是「确认候选词」，抢过来发送会把半成品发出去；
        // 2) Shift/Ctrl/Alt/Meta 任一修饰键按下——用户明确想要换行或别的操作；
        // 3) 输入框里空着、但有待上传附件——交给 form 的 submit 逻辑自己判断，
        //    这里仍然走 requestSubmit，因为「有附件时发送」是正常诉求。
        r.input.onkeydown=e=>{
            if(e.key!=="Enter")return;
            if(e.shiftKey||e.ctrlKey||e.altKey||e.metaKey)return;
            if(composing||e.isComposing||e.keyCode===229)return;
            e.preventDefault();
            r.form.requestSubmit();
        };
        root.querySelectorAll("[data-entry]").forEach(b=>b.onclick=()=>{const n=Number(b.dataset.entry),text=["这是我第一次做研究，我感兴趣的方向是：","我想了解这个研究方向的现状：","我目前的研究问题是：\n想请你帮我设计或完善方案。"][n];if(r.input.value.trim()&&r.input.value.trim()!==text&&!window.confirm('输入框已有草稿，是否保留并追加这段开场提示？'))return;r.mode.value=n===0 ? "beginner" : "direct";r.stage.value=["orientation","literature","design"][n];r.input.value=r.input.value.trim()&&r.input.value.trim()!==text?r.input.value+'\n\n'+text:text;saveDraft(v);r.input.focus();});
        for(const input of [r.mode,r.stage,r.goal])input.addEventListener("input",()=>saveDraft(v));
        r.domain.onchange=()=>{v.domainConfirmed=!!r.domain.value;saveDraft(v);paintHeader(v);};
        r.belongs.onchange=()=>{if(v.cid||v.startPending||v.pending)return;if(r.belongs.value==="__more__"){r.belongs.value=v.pid || "";g.app.navigate({page:"create"});}else g.app.navigate({projectId:r.belongs.value || null,conversationId:null,page:"dashboard"});};
        r.saveSettings.onclick=()=>v.cid ? settings(v).catch(e=>fail(v,e)) : notice(v,"设置已留在当前草稿，首次发送时才创建会话并保存。");
        bindModelPicker(v);
        r.import.setAttribute('aria-label','导入／查看论文');r.import.onclick=()=>{if(!v.pid){chooseFile(v);return;}if(v.material?.teaching){openMaterial(v,'papers');return;}const d=E('dialog','case-dialog');d.append(E('h3','','当前项目资料'),button('添加待上传论文',()=>{d.close();d.remove();chooseFile(v);}),button('查看已有资料',()=>{d.close();d.remove();openMaterial(v,'papers');}),button('取消',()=>{d.close();d.remove();}));v.root.append(d);d.showModal();};r.rename.onclick=()=>renameConversation(v.pid,v.cid,v.meta.title);
        r.renameProject.onclick=()=>renameProject(v.pid,projectName(v.pid));r.deleteProject.onclick=()=>deleteProject(v.pid,projectName(v.pid));r.pendingItems.onclick=()=>g.app.navigate({page:'human'});
        r.relationship.onclick=()=>{r.relationshipHint.hidden=false;};
        for(const [id,label] of [['overview','研究概况'],['papers','文献与报告'],['plans','研究方案']]){const tab=button(label,()=>selectMaterialTab(v,id));tab.id='ch-tab-'+id;tab.dataset.tab=id;tab.setAttribute('role','tab');tab.setAttribute('aria-controls','ch-material-content');r.materialTabs.append(tab);}
        r.materialScroll.id='ch-material-content';r.materialScroll.setAttribute('role','tabpanel');
        r.materialTabs.addEventListener('keydown',e=>{if(!['ArrowLeft','ArrowRight','Home','End'].includes(e.key))return;const tabs=[...r.materialTabs.children],i=tabs.indexOf(document.activeElement);if(i<0)return;e.preventDefault();const n=e.key==='Home'?0:e.key==='End'?tabs.length-1:(i+(e.key==='ArrowRight'?1:-1)+tabs.length)%tabs.length;selectMaterialTab(v,tabs[n].dataset.tab);tabs[n].focus();});
        r.identity.onclick=async()=>{if(v.pid)try{await navigator.clipboard.writeText(v.pid);notice(v,'项目编号：'+v.pid+'（已复制）');}catch(_){notice(v,'项目编号：'+v.pid);}};
        r.panelToggle.onclick=()=>{const open=r.panel.hidden;panel(v,open);if(open)selectMaterialTab(v,'overview');};r.panelClose.onclick=()=>panel(v,false);r.refresh.onclick=()=>refreshMaterials(v).catch(e=>fail(v,e));
        r.panelWide.onclick=()=>{const wide=root.querySelector('.ch-shell').classList.toggle(r.pdfHost.hidden?'reading-wide':'pdf-wide');r.panelWide.textContent=wide?'恢复侧栏':'扩大阅读';};
        r.pdfRead.onclick=()=>{
            if(!v.pdfViewer?.version || !v.pdfViewer.ready || !v.writable)return;
            v.fullReading={paper_id:v.pdfViewer.id,version:v.pdfViewer.version};
            paintPdfShortcut(v);
            if(innerWidth<=900)panel(v,false);
            r.input.focus();
        };
        r.pdfMaterials.onclick=()=>openMaterial(v,"papers");
        r.downloadToggle.onclick=()=>{const open=r.downloadPanel.hidden;closePopups();if(!r.panel.hidden)panel(v,false,{restore:false});r.downloadPanel.hidden=!open;r.downloadToggle.setAttribute("aria-expanded",String(open));if(open){placeDownloads(v);downloads(v);}};
        window.addEventListener("resize",()=>{placeDownloads(v);if(!r.panel.hidden){root.querySelector('.ch-center').inert=innerWidth<=900;r.panel.setAttribute('role',innerWidth<=900?'dialog':'complementary');if(innerWidth<=900)r.panel.setAttribute('aria-modal','true');else r.panel.removeAttribute('aria-modal');}},{signal:v.reads.signal});
        r.earlier.onclick=()=>pageMessages(v,{earlier:true});r.latest.onclick=async()=>{if(v.cid)await pageMessages(v,{replace:true}).catch(e=>fail(v,e));if(current(v)){r.messages.scrollTop=r.messages.scrollHeight;r.latest.hidden=true;}};
        root.addEventListener("keydown",e=>{if(e.key==='Tab'&&!r.panel.hidden&&innerWidth<=900){const nodes=[...r.panel.querySelectorAll('button:not(:disabled):not([tabindex="-1"]),a[href],input,summary,[tabindex="0"]')].filter(n=>n.getClientRects().length);const first=nodes[0],last=nodes.at(-1);if(e.shiftKey&&document.activeElement===first){e.preventDefault();last?.focus();}else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first?.focus();}}});
        r.messages.addEventListener("scroll",()=>{r.latest.hidden=r.messages.scrollHeight-r.messages.scrollTop-r.messages.clientHeight<60;});
        paintHeader(v);paintMessages(v);paintMaterials(v);paintProjects();conversations(v.pid);recentConversations();
        (async()=>{
            try{const cap=await capabilities();if(!current(v))return;
                for(const d of cap.domains)r.domain.add(new Option(d.label,d.value));r.domain.value=v.domainConfirmed ? draft.domain || '' : '';
                if(v.pid)await refreshMaterials(v);if(!current(v))return;
                if(v.cid){const meta=await request(path(v),{signal:v.reads.signal});if(!current(v))return;v.meta=meta.conversation;setSettings(v,v.meta);settleDiscussionDraft(v,v.pendingDiscussion);await pageMessages(v);}
                if(!current(v))return;v.writable=v.material?.research_scope?.supported!==false;r.loading.textContent="";
                v.pending=store.get(pendingKey(v));
                if(v.pending && v.cid){const body=v.pending.body;merge(v,[{message_id:"pending:"+body.request_id,request_id:body.request_id,role:"user",content:body.content,optimistic:true}]);v.requests[body.request_id]={status:v.pending.awaiting_upload?'not_submitted':'unknown',error:v.pending.awaiting_upload?'已保留项目、文字和原上传编号，请重新选择文件后继续。':null};if(!v.pending.awaiting_upload)await checkRequest(v,body.request_id,true);}
                // 恢复本会话未结束的检索任务（刷新/重进后继续显示真实状态，不重启任务）。
                if(v.cid && g.cap?.research_search && !v.material?.teaching){try{const list=await request(path(v,"/research-tasks")+"?limit=10",{signal:v.reads.signal});if(current(v)){for(const t of list.tasks)v.tasks[t.task_id]={...v.tasks[t.task_id],...t};paintTasks(v);for(const t of list.tasks)pollTask(v,t.task_id);}}catch(e){if(e.name!=="AbortError" && current(v))notice(v,"检索任务状态暂时无法读取："+e.message);}}
                paintHeader(v);paintMessages(v,{initial:true});schedule(v);
                if(g.pendingRead?.pid===v.pid){const target=g.pendingRead;g.pendingRead=null;await openMaterial(v,target.suggestionId?'proposal':'record',target.suggestionId || target.itemId);}
            }catch(e){if(e.name!=="AbortError"){r.loading.textContent=e.data?.detail?.code==='conversation_moved'?'对话已移动':'读取失败';fail(v,e);if(e.data?.detail?.code!=='conversation_moved')r.error.append(button("重新核对接口与材料",()=>g.app.navigate({...g.app.getRoute(),replace:true})));}}
        })();
    }
    function init(app){g.app=app;
        const expanded=store.get('sra.ch.expandedFolders',[]);g.expandedFolders=new Set(Array.isArray(expanded)?expanded.filter(pid=>typeof pid==='string').slice(-30):[]);
        document.querySelectorAll("#nav .nav-item").forEach(n=>{n.tabIndex=0;n.setAttribute("role","button");n.onkeydown=e=>{if(e.key==="Enter" || e.key===" "){e.preventDefault();n.click();}};});
        $("ch-new").onclick=()=>app.navigate({projectId:null,conversationId:null,page:"dashboard"});
        $('ch-project-new').onclick=()=>{const route=app.getRoute();if(!route.projectId)return;app.navigate({projectId:route.projectId,conversationId:null,page:'dashboard'});};
        $('ch-current-project').onclick=()=>{if(app.getRoute().projectId)app.navigate({page:'project-overview'});};
        $('ch-sidebar-help').onclick=()=>$('topbar-help').click();
        document.querySelectorAll('.ch-current-materials .nav-item').forEach(n=>n.addEventListener('keydown',e=>{if((e.key==='Enter'||e.key===' ')&&n.getAttribute('aria-disabled')!=='true'){e.preventDefault();n.click();}}));
        $('ch-conversation-collapse').onclick=()=>{g.recentWindow=5;recentConversations();};
        const toggleSide=()=>{if(innerWidth<=900){const open=document.body.classList.toggle('ch-nav-open');$('ch-menu').setAttribute('aria-expanded',String(open));if(open){g.revealedFolderConversation=null;paintProjects();}}else {const collapsed=document.body.classList.toggle('ui-sidebar-collapsed');store.set('sra.ch.sidebarCollapsed',collapsed);$('ch-menu').setAttribute('aria-expanded',String(!collapsed));}};
        document.body.classList.toggle('ui-sidebar-collapsed',store.get('sra.ch.sidebarCollapsed',false));
        $('ch-sidebar-collapse').onclick=toggleSide;
        let searchTimer;$("ch-project-search").oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>projects(),180);};
        let conversationSearchTimer;$('ch-conversation-search').oninput=()=>{clearTimeout(conversationSearchTimer);g.recentWindow=5;conversationSearchTimer=setTimeout(()=>recentConversations(),180);};
        g.projectExpanded=store.get("sra.ch.projectsExpanded",false);
        $("ch-project-expand").onclick=()=>{g.projectExpanded=!g.projectExpanded;store.set("sra.ch.projectsExpanded",g.projectExpanded);projects();};
        $("ch-project-manage").onclick=()=>app.navigate({page:"create"});
        $("ch-menu").onclick=toggleSide;
        for(const [id,body] of [['ch-recent-group','ch-recent-body'],['ch-project-group','ch-project-body']]){const control=$(id),region=$(body);region.hidden=store.get('sra.ch.collapsed.'+id,false);control.setAttribute('aria-expanded',String(!region.hidden));control.onclick=()=>{region.hidden=!region.hidden;control.setAttribute('aria-expanded',String(!region.hidden));store.set('sra.ch.collapsed.'+id,region.hidden);};}
        document.addEventListener('click',e=>{const summary=e.target.closest('summary'),popup=summary?.parentElement?.matches(popupSelector)?summary.parentElement:null;if(popup){closePopups(popup);if(g.v&&!g.v.r.panel.hidden&&innerWidth<=900)panel(g.v,false,{restore:false});return;}document.querySelectorAll(popupSelector).forEach(n=>{if(n.open && (!n.contains(e.target)||e.target.closest('button,a')&&!e.target.closest('[data-research-step]')))n.open=false;});const v=g.v;if(v&&!v.r.downloadPanel.hidden&&!v.r.downloadPanel.contains(e.target)&&!v.r.downloadToggle.contains(e.target)){v.r.downloadPanel.hidden=true;v.r.downloadToggle.setAttribute('aria-expanded','false');}},true);
        document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!document.querySelector('dialog[open]')){const opened=!!document.querySelector(popupSelector.split(',').map(s=>s+'[open]').join(',')) || g.v&&!g.v.r.downloadPanel.hidden;if(opened)closePopups(null,{focus:true});else if(g.v&&!g.v.r.panel.hidden)panel(g.v,false);document.body.classList.remove('ch-nav-open');$('ch-menu').setAttribute('aria-expanded',String(innerWidth>900&&!document.body.classList.contains('ui-sidebar-collapsed')));}});
        window.addEventListener("sra:projects-changed",()=>{g.folders.clear();projects();recentConversations();});
        window.addEventListener("sra:context",()=>{if(!g.app.getRoute().conversationId)g.revealedFolderConversation=null;navigationContext();paintProjects();projects();recentConversations();if(g.app.getRoute().projectId!==g.sidePid)conversations(g.app.getRoute().projectId);});
        function refreshEvidence(v) {
            for(const state of v?.sourceViews?.values() || []){
                if(state.available() && !state.saving && !state.loading)state.refresh(true);
            }
        }
        window.addEventListener("sra:papers-changed",event=>{
            if(g.v?.pid===event.detail?.projectId && !event.detail?.fromDirection)refreshEvidence(g.v);
        });
        window.addEventListener("focus",()=>{
            const v=g.v;
            if(!v?.pid)return;
            refreshEvidence(v);
            refreshMaterials(v).catch(e=>{if(e.name!=="AbortError")fail(v,e);});
        });
        window.addEventListener("sra:discuss",e=>{const route=app.getRoute();if(e.detail.projectId!==route.projectId)return;const key="sra.ch.draft."+scope(route.projectId,route.conversationId),draft=store.get(key,{});if(!draft.text?.trim())draft.text=e.detail.message || "";draft.selectedItemId=e.detail.itemId || null;store.set(key,draft);app.navigate({page:"dashboard"});});
        projects();
    }
    function showPlan(pid,itemId){g.pendingRead={pid,itemId};g.app.navigate({projectId:pid,conversationId:g.app.getRoute().projectId===pid?g.app.getRoute().conversationId:null,page:'dashboard'});}
    function showProposal(pid,cid,suggestionId){g.pendingRead={pid,suggestionId};g.app.navigate({projectId:pid,conversationId:cid,page:'dashboard'});}
    window.SRA_CONVERSATIONS={init,mount,leave,capabilities,showPlan,showProposal};
})();
