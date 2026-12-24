/* Discovery shares project libraries and account-bound fetch; no model calls. */
window.SRA_DISCOVERY=(()=>{
const n=(tag,text)=>{const x=document.createElement(tag);if(text)x.textContent=text;return x;};
const button=(text,fn)=>{const b=n('button',text);b.type='button';b.className='btn btn-secondary btn-sm';b.onclick=fn;return b;};
const link=(text,url)=>{const a=n('a',text);if(/^https?:\/\//.test(url||'')||((url||'').startsWith('/')&&!(url||'').startsWith('//'))){a.href=url;a.target='_blank';a.rel='noopener noreferrer';}return a;};
async function request(url,body,method='POST'){const r=await fetch(url,body===undefined?{}:{method,headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const v=await r.json().catch(()=>{throw Error('服务暂时无法处理请求，请先刷新核对保存状态，再决定是否重试。');});if(!r.ok)throw Error(typeof v.detail==='string'?v.detail:'输入或保存失败，请核对字段与来源');return v;}
function field(root,label,value){root.append(n('p',label+'：'+(Array.isArray(value)?value.join('、')||'未核实':value||'未核实')));}
const label={team:'团队',author:'学者',challenge:'竞赛榜题'};
async function mount(host,app){
 host.append(n('h2','发现研究线索'),n('p','还说不出具体兴趣？先从真实的人、团队或需求了解研究主题。这里只发现线索，不判断研究缺口或生成方案。'));
 const controls=n('div');controls.className='card';const direction=n('select');direction.setAttribute('aria-label','专业方向');direction.add(new Option('请选择专业方向',''));direction.add(new Option('信息安全','security'));
 const query=n('input');query.className='input';query.placeholder='学者、团队名称或已保存的来源链接';query.setAttribute('aria-label','查找已保存对象');
 const type=n('select');type.setAttribute('aria-label','发现方式');for(const [v,t]of [['','从学者或团队找'],['challenge','从竞赛榜题找'],['followed','我的关注']])type.add(new Option(t,v));
 controls.append(direction,type,query);host.append(controls);const scope=n('p'),status=n('p'),projects=n('section');host.append(scope,projects,status);status.setAttribute('role','status');
 const project=n('select');project.setAttribute('aria-label','带入哪个项目');projects.append(n('strong','带入项目：'),project);
 async function projectList(selected){const list=await request('/api/projects?limit=100');project.replaceChildren(new Option('请选择项目',''));for(const p of list.projects)project.add(new Option(p.topic,p.project_id));project.value=selected||app?.getRoute().projectId||'';}
 await projectList();const projectName=n('input');projectName.placeholder='新线索项目名称';projectName.className='input';projects.append(projectName,button('新建线索项目',async()=>{try{const p=await request('/api/projects',{topic:projectName.value.trim(),domain:'security'});await projectList(p.project_id);status.textContent='项目已创建，尚未确认研究问题，也未启动模型。';}catch(e){status.textContent=e.message;}}));
 const list=n('section');host.append(list);
 const showError=e=>{status.textContent=e.message;};
 let renderSequence=0;
 async function render(){
  const sequence=++renderSequence;
  if(!direction.value){list.replaceChildren(n('p','请选择“信息安全”开始，也可以继续使用原有兴趣对话入口。'));return;}
  try{const qs=new URLSearchParams({q:query.value,kind:type.value==='challenge'?'challenge':'',followed:type.value==='followed'?'true':'false'});const data=await request('/api/discovery/objects?'+qs);if(sequence!==renderSequence||!host.isConnected)return;scope.textContent=data.scope+' '+(data.live_refresh?'固定团队官网作品页可手动刷新。':'当前为本地来源快照；未启用团队网页刷新。');list.replaceChildren();
   for(const obj of data.objects.filter(o=>type.value==='challenge'||type.value==='followed'||o.kind!=='challenge')){
    const card=n('article');card.className='card';card.setAttribute('data-discovery-id',obj.id);card.append(n('h3',obj.name),n('p',label[obj.kind]+' · '+(obj.institution||obj.edition||'')),n('p',obj.relation),n('p',obj.verification),obj.homepage?link('打开原始主页或公告',obj.homepage):n('span','仅本地附件，无公告网址'),n('p',obj.kind==='challenge'?obj.event_status:(obj.follow?'已关注 · 新发现 '+obj.new_count+' 条':'尚未关注')));
    card.append(button('查看依据与详情',()=>detail(obj.id)));list.append(card);
   }
   if(!list.children.length)list.append(n('p','没有匹配的已保存对象。可在下方录入新主页或榜题；仅同名不能自动关联。'));
  }catch(e){showError(e);}
 }
 direction.onchange=render;type.onchange=render;let debounce;query.oninput=()=>{clearTimeout(debounce);debounce=setTimeout(render,250);};
 async function detail(id){
  const dialog=n('dialog');dialog.setAttribute('aria-label','发现对象详情');dialog.style.cssText='width:min(900px,92vw);max-height:88vh;overflow:auto;padding:24px;border:1px solid var(--color-border-strong);border-radius:14px;background:var(--color-surface);color:var(--color-text);line-height:1.7';document.body.append(dialog);dialog.showModal();dialog.addEventListener('close',()=>dialog.remove(),{once:true});
  let obj;const body=n('div'),feedback=n('p');feedback.setAttribute('role','status');dialog.append(button('关闭',()=>dialog.close()),feedback,body);
  async function load(){
   obj=await request('/api/discovery/objects/'+encodeURIComponent(id));body.replaceChildren(n('h2',obj.name),n('p',obj.relation));
   field(body,'对象类型',label[obj.kind]);field(body,'机构（当前来源快照，非每篇论文发表时机构）',obj.institution);field(body,'来源核验状态',obj.verification);field(body,'来源快照核验时间',obj.verified_at);field(body,'作品页上次成功更新',obj.last_success_at);if(obj.last_error)field(body,'最近刷新失败（原结果保留）',obj.last_error);
   body.append(obj.homepage?link('打开原始主页或公告',obj.homepage):n('p','没有公告网址，依据为本人上传的本地附件。'));field(body,id.startsWith('user_')?'用户提供的方向（未独立核验）':'官网列出的研究方向',obj.topics);if(obj.kind==='team')field(body,id.startsWith('user_')?'用户提供成员（未独立核验）':'官网列出成员（不含同校其他团队）',obj.members);
   if(obj.kind==='author'){field(body,'ORCID',obj.orcid);body.append(link(obj.scholar_url?'打开已核实 Google Scholar 个人页':'在 Google Scholar 搜索',obj.scholar_url||'https://scholar.google.com/scholar?q='+encodeURIComponent(obj.name)));body.append(n('p','未取得可核实的 Scholar 个人页时只提供搜索链接。同名候选应按机构、共同作者和代表作分别核对。'));}
   const sources=n('details');sources.open=true;sources.append(n('summary','原始来源与支持位置'));
   for(const source of obj.sources||[]){const row=n('div');row.append(link('打开来源',source.url));field(row,'支持位置',source.location);field(row,'支持片段或核对说明',source.excerpt);sources.append(row);}body.append(sources);
   if(obj.bundled_attachment)body.append(link('打开本地原榜题PDF（已保存快照）','/api/discovery/resources/challenge-24.pdf'));
   if(obj.attachment_id){field(body,'附件名称',obj.attachment_name||'旧附件（原名未保存）');body.append(link('打开本人上传的原始附件','/api/discovery/attachments/'+obj.attachment_id));}
   if(obj.kind!=='challenge'){
    body.append(button(obj.follow?'取消关注':'关注并建立基线',async()=>{try{await request('/api/discovery/objects/'+id+'/follow',{active:!obj.follow});await load();await render();}catch(e){feedback.textContent=e.message;}}),button('手动刷新成果',async e=>{const refreshButton=e.currentTarget;refreshButton.disabled=true;try{const r=await request('/api/discovery/objects/'+id+'/refresh',{});await load();feedback.textContent=r.last_error||'刷新完成。新发现只代表相对已查看基线的新线索，不代表论文刚发表。';await render();}catch(e){feedback.textContent=e.message;}finally{refreshButton.disabled=false;}}));
    field(body,'上次查看以来新发现',obj.new_works.length+' 条');if(obj.new_works.length){const updates=n('section');updates.append(n('h3','上次查看以来新发现的作品'));for(const w of obj.new_works)updates.append(n('p',w.title));body.append(updates);}
    body.append(button('标记当前成果已查看',async()=>{try{await request('/api/discovery/objects/'+id+'/seen',{});await load();await render();}catch(e){feedback.textContent=e.message;}}));
    body.append(n('h3','代表作与近期成果（来源列表中的作品，不代表当前成员归属）'));const filter=n('input');filter.placeholder='筛选作品题名或作者';filter.className='input';const works=n('div');body.append(filter,works);
    function renderWorks(){works.replaceChildren();let shown=0;for(const w of obj.works||[]){if(filter.value&&!JSON.stringify(w).toLowerCase().includes(filter.value.toLowerCase()))continue;if(shown++>=20)continue;const row=n('article');row.className='card';row.setAttribute('data-work-key',w.key);row.append(n('strong',w.title));field(row,'作者（原顺序）',w.authors);field(row,'书目提供方',w.provider);field(row,'发表记录',String(w.year||'年份未核实')+' · '+w.venue);if(w.venue_as_listed&&w.venue_as_listed!==w.venue)field(row,'官网原出处写法',w.venue_as_listed);field(row,'DOI',w.doi);row.append(link('查看作品来源',w.source_url),n('p','对象关联依据：'+w.relation_excerpt),link('查看对象与作品的关联来源',w.relation_url));row.append(button('将论文加入项目',async()=>{try{if(!project.value)throw Error('请先在发现页面选择或新建项目');const r=await request('/api/projects/'+project.value+'/discovery/add',{object_id:id,work_key:w.key});feedback.textContent=(r.already_added?'已存在，未重复创建。':'已作为书目线索加入现有文献库。')+' 尚无原文时不能依赖全文回答。';feedback.append(button('从项目文献库打开',()=>{dialog.close();app.navigate({page:'papers',projectId:project.value,conversationId:null});}));}catch(e){feedback.textContent=e.message;}}));works.append(row);}if(shown>20)works.append(n('p','匹配超过20条，请按题名或作者缩小筛选；完整快照已保留。'));}
    filter.oninput=renderWorks;renderWorks();
   }else{
    field(body,'届次',obj.edition);field(body,'出题单位',obj.issuer);field(body,'任务要求',obj.requirements);field(body,'交付物',obj.deliverables);field(body,'截止日期',obj.deadline);field(body,'截止日期依据',obj.deadline_note);field(body,'状态',obj.event_status);field(body,'材料性质',({original_call:'原始榜题',submission:'参赛作品',award_news:'获奖新闻'})[obj.source_kind]||'未核实');body.append(n('p','榜题需求可以启发方向，不构成学术空白或创新性证明。'));
    body.append(button('将榜题需求加入项目',async()=>{try{if(!project.value)throw Error('请先选择或新建项目');const r=await request('/api/projects/'+project.value+'/discovery/add',{object_id:id});feedback.textContent=r.already_added?'已在项目中，未重复添加。':'已保存为项目需求材料，未自动确认研究问题。';feedback.append(button('从项目资料查看',()=>{dialog.close();app.navigate({page:'papers',projectId:project.value,conversationId:null});}));}catch(e){feedback.textContent=e.message;}}));
   }
   if(id.startsWith('user_'))body.append(button('补充或更正此对象',()=>customForm(obj)));
  }
  try{await load();}catch(e){feedback.textContent=e.message;}
 }
 function customForm(old){
  const d=n('dialog');d.setAttribute('aria-label','补充发现来源');d.style.cssText='width:min(780px,92vw);max-height:85vh;overflow:auto;padding:24px';const form=n('form'),feedback=n('p');d.append(button('关闭',()=>d.close()),n('h3','录入新来源（不自动访问网址）'),n('p','用户提供的内容标记为未独立核验；仅有姓名、同校或相似题名不会自动合并对象。'),feedback,form);document.body.append(d);d.showModal();d.onclose=()=>d.remove();
  const inputs={};const fields={kind:'对象类型',name:'对象或榜题原名',homepage:'官网或原始公告链接',institution:'机构（待核实可留空）',relation:'与信息安全的关系及依据',topics:'研究方向（每行一个）',members:'可核对成员（每行一位，仍标用户提供）',source_kind:'依据属于哪类材料',evidence_excerpt:'来源支持片段与位置',edition:'榜题届次',issuer:'出题单位',requirements:'任务要求（未说明留空）',deliverables:'交付物（未说明留空）',deadline:'截止日期 YYYY-MM-DD（未核实留空）',works:'代表作 JSON 数组（可留空；各项含 title/authors/year/venue/work_type/doi/source_url/relation_url/relation_excerpt）'};
  for(const [k,t]of Object.entries(fields)){const l=n('label',t),input=n(['kind','source_kind'].includes(k)?'select':['evidence_excerpt','requirements','deliverables','works','topics','members'].includes(k)?'textarea':'input');if(k==='kind')for(const [v,t]of [['team','团队'],['author','学者'],['challenge','竞赛榜题']])input.add(new Option(t,v));if(k==='source_kind')for(const [v,t]of [['team_homepage','团队官网'],['author_homepage','学者本人主页'],['original_call','原始榜题公告或方案'],['submission','参赛作品材料'],['award_news','获奖新闻（不是原榜题）']])input.add(new Option(t,v));input.name=k;input.style.cssText='display:block;width:100%;margin:6px 0 12px';input.value=k==='works'?JSON.stringify(old?.works?.map(({key,...w})=>w)||[]):['topics','members'].includes(k)?(old?.[k]||[]).join('\n'):old?.[k]||(k==='kind'?'team':k==='source_kind'?'team_homepage':'');if(['kind','name','homepage','source_kind'].includes(k))input.required=true;l.append(input);if(k==='works'){const advanced=n('details');advanced.append(n('summary','批量代表作（可选高级设置）'),l);form.append(advanced);}else form.append(l);inputs[k]=input;}
  const workForm=n('details');workForm.append(n('summary','补充一篇代表作（可选）'));const workInputs={};
  for(const [key,title]of Object.entries({title:'论文题名',authors:'作者（每行一位，原顺序）',year:'发表年份（可留空）',venue:'发表期刊或会议全称',doi:'DOI（可留空）',source_url:'作品原始记录链接',relation_url:'证明与该对象有关的来源链接',relation_excerpt:'关联依据的具体片段或位置'})){const l=n('label',title),i=n(key==='authors'||key==='relation_excerpt'?'textarea':'input');i.name='work_'+key;i.style.cssText='display:block;width:100%;margin:6px 0 12px';l.append(i);workForm.append(l);workInputs[key]=i;}
  form.append(workForm);
  const attachment=n('input');attachment.type='file';attachment.accept='.pdf,.txt';attachment.setAttribute('aria-label','来源附件');form.append(n('p','榜题提供公告链接或本地附件至少一项即可，无需占位网址。学者和团队仍需主页。可上传原始 PDF/TXT 附件（最多8MB、30页），仅本地解析，不外发。'),attachment);const submit=n('button','保存用户来源');submit.type='submit';submit.className='btn';form.append(submit);
  function sourceRequirement(){inputs.homepage.required=inputs.kind.value!=='challenge';}
  inputs.kind.onchange=sourceRequirement;sourceRequirement();
  form.addEventListener('submit',e=>{
   if(inputs.kind.value==='challenge'&&!inputs.homepage.value.trim()&&!attachment.files.length&&!old?.attachment_id){
    e.preventDefault();e.stopImmediatePropagation();feedback.textContent='榜题链接或本地附件至少提供一项，请填写公告链接或上传原始附件。';
   }
  });
  form.onsubmit=async e=>{e.preventDefault();submit.disabled=true;try{const value={};for(const [k,input]of Object.entries(inputs))value[k]=input.value.trim();value.works=JSON.parse(value.works||'[]');if(workInputs.title.value.trim()){const w={};for(const [k,i]of Object.entries(workInputs))w[k]=i.value.trim();w.authors=w.authors.split('\n').map(s=>s.trim()).filter(Boolean);w.year=w.year?Number(w.year):null;w.work_type='article';w.relation_url=w.relation_url||value.homepage;if(!w.authors.length||!w.source_url||!w.relation_excerpt)throw Error('补充代表作时，请填写作者、作品链接和关联依据；发表类型可在加入文献库后进一步核对。');value.works.push(w);}for(const k of ['topics','members'])value[k]=value[k].split('\n').map(s=>s.trim()).filter(Boolean);if(attachment.files.length){const body=new FormData();body.append('file',attachment.files[0]);const r=await fetch('/api/discovery/attachments',{method:'POST',body});const v=await r.json().catch(()=>{throw Error('服务暂时无法处理请求，请先刷新核对保存状态，再决定是否重试。');});if(!r.ok)throw Error(v.detail);value.attachment_id=v.attachment_id;if(!value.evidence_excerpt)value.evidence_excerpt=v.excerpt.slice(0,5000);}else if(old?.attachment_id)value.attachment_id=old.attachment_id;
   const r=await request('/api/discovery/objects'+(old?'/'+old.id:''),{object:value,revision:old?.revision},old?'PUT':'POST');d.close();direction.value='security';await render();await detail(r.id);
  }catch(e){feedback.textContent=e.message;}finally{submit.disabled=false;}};
 }
 host.append(button('补充学者、团队或榜题来源',()=>customForm()));await render();
}
function paperOrigin(item,pid,paper){
 for(const origin of paper.discovery_origins||[]){
  const p=n('p','发现线索来源：'+origin.name+' · '+origin.verification);
  p.append(link('查看原始来源',origin.url));
  if(origin.association_note)p.append(n('span',' · '+origin.association_note));
  if(origin.linked_clue_ids?.length)p.append(n('span',' · 由 '+origin.linked_clue_ids.length+' 条线索关联提供'));
  item.append(p);
 }
 if(!paper.bibliographic_only)return;
 item.append(n('p','书目线索与原文分别保留。已关联PDF时阅读使用实际原文；没有可读原文时会提示补充。'));
 if(paper.discovery_pdf_id)item.append(link('打开用户关联的原文材料','/?page=papers&project='+encodeURIComponent(pid)+'&paper='+encodeURIComponent(paper.discovery_pdf_id)));
 async function manage(){
  const d=n('dialog');d.setAttribute('aria-label','关联原文材料');d.style.cssText='padding:24px;width:min(720px,92vw);max-height:85vh;overflow:auto';
  const body=n('div'),msg=n('p');msg.setAttribute('role','status');
  d.append(button('关闭',()=>d.close()),n('h3','核对并管理原文关联'),n('p','先用本页上传入口导入PDF。更换或解除只影响今后的选材；原文件、已有引文和页码均不改动。'),msg,body);
  document.body.append(d);d.showModal();d.onclose=()=>d.remove();
  let state,busy=false;
  async function save(pdfId){
   if(busy)return;busy=true;
   try{
    const result=await request('/api/projects/'+pid+'/discovery/link-pdf',{clue_id:paper.paper_id,pdf_id:pdfId,expected_revision:state.revision});
    await load();msg.textContent=(result.already_applied?'当前选择已保存，无需重复操作。':'关联已更新。')+result.notice+(result.warnings||[]).join(' ');
    const app=window.__sraApp;
    if(app?.getRoute().projectId===pid&&app.getRoute().page==='papers')app.navigate({page:'papers',projectId:pid,replace:true});
    window.dispatchEvent(new CustomEvent('sra:papers-changed',{detail:{projectId:pid}}));
   }catch(e){msg.textContent=e.message;}finally{busy=false;}
  }
  async function load(){
   const values=await Promise.all([request('/api/projects/'+pid+'/discovery/link-pdf?clue_id='+encodeURIComponent(paper.paper_id)),request('/api/projects/'+pid+'/papers')]);
   state=values[0];body.replaceChildren();field(body,'书目线索',state.clue_title);
   field(body,'当前关联PDF',state.pdf_id?(state.pdf_title||'原文记录已不存在'):'未关联');
   if(state.pdf_id&&!state.pdf_exists)body.append(n('p','当前关联的PDF原件缺失，可更换或解除，不会修改历史引用。'));
   if(state.pdf_exists)body.append(link('查看当前关联原文','/api/projects/'+encodeURIComponent(pid)+'/papers/'+encodeURIComponent(state.pdf_id)+'/pdf'));
   const select=n('select');select.setAttribute('aria-label','已上传PDF');select.add(new Option('请选择PDF',''));
   for(const p of values[1].papers.filter(p=>p.pdf_path))select.add(new Option(p.title,p.paper_id));
   select.value=state.pdf_id||'';const preview=n('p');
   const showChoice=()=>{preview.textContent='将要关联PDF：'+(select.selectedOptions[0]?.textContent||'未选择');};
   select.onchange=showChoice;showChoice();body.append(n('label','选择新的原文材料'),select,preview);
   body.append(button(state.pdf_id?'确认更换原文':'确认原文关联',()=>{if(!select.value){msg.textContent='请先选择本项目已上传的PDF。';return;}save(select.value);}));
   if(state.pdf_id)body.append(button('确认解除关联',()=>save(null)));
  }
  try{await load();}catch(e){msg.textContent=e.message;}
 }
 if(paper.discovery_pdf_id)item.append(button('查看当前关联',manage),button('更换原文',manage),button('解除关联',manage));
 else item.append(button('关联本项目已上传PDF',manage));
}

async function projectMaterials(host,pid){if(!pid)return;const panel=n('section');host.append(panel);try{const data=await request('/api/projects/'+pid+'/discovery/materials');if(!data.requirements.length)return;panel.className='card';panel.append(n('h3','从竞赛带入的项目需求（未自动确认为研究问题）'));for(const m of data.requirements){const row=n('details');row.append(n('summary',m.name+' · '+(m.edition||'届次未核实')));for(const [k,t]of Object.entries({issuer:'出题方',requirements:'任务要求',deliverables:'交付物',deadline:'截止日期',deadline_note:'截止日期依据与原文分歧',event_status:'状态',attachment_name:'附件名称'}))field(row,t,m[k]);for(const s of m.sources||[]){row.append(link('打开榜题依据',s.url));field(row,'原文位置',s.location);}if(m.bundled_attachment)row.append(link('打开保存的原榜题PDF','/api/discovery/resources/challenge-24.pdf'));if(m.attachment_id)row.append(link('打开上传附件','/api/discovery/attachments/'+m.attachment_id));field(row,'来源状态',m.origin.verification);panel.append(row);}}catch(e){panel.textContent='需求资料暂时无法读取：'+e.message;}}
return{mount,paperOrigin,projectMaterials};
})();
