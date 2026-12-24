/* Real browser acceptance. No models, original workspace data, credentials or synthetic rows in live mode.
 * Run from the repository with node tests/direction_sources_browser.cjs <output> live|replay [case,...]
 */
const fs = require("node:fs"), path = require("node:path"), assert = require("node:assert/strict");
const {spawn} = require("node:child_process"), {chromium} = require("playwright");
const {setTimeout: pause} = require("node:timers/promises");
const dir = path.resolve(process.argv[2]), mode = process.argv[3];
assert(["live","replay"].includes(mode));
fs.mkdirSync(dir,{recursive:true});
assert(!fs.existsSync(path.join(dir,"data")), "Use a new output folder for every run");
const port = Number(process.env.SRA_TEST_PORT || (mode==="live"?8663:8664)), base = "http://127.0.0.1:"+port;
const python = process.env.SRA_PYTHON || path.resolve(process.platform==="win32"?"venv/Scripts/python.exe":"venv/bin/python");
const server = spawn(python,["-m","tests.direction_sources_server",dir,String(port),mode],{windowsHide:true,stdio:["ignore","pipe","pipe"]});
const log = fs.createWriteStream(path.join(dir,"server.log"));
server.stdout.pipe(log);server.stderr.pipe(log);
const desktop = {width:1500,height:1080}, mobile = {width:390,height:844};
const receipts = {mode, viewport:[desktop,mobile], cases:{}, errors:[], shots:[]};
let browser, page, data, activeCase;
const loc = css => page.locator(css);
const btn = (name,root=page) => root.getByRole("button",{name,exact:true});
const click = async(name,root) => btn(name,root).click();
const get = async url => {const r=await page.request.get(base+url);assert(r.ok(),url+" "+r.status());return r.json();};
const until = async(fn,msg,ms=20000)=>{
    const start=Date.now();
    while(Date.now()-start<ms){if(await fn())return;await pause(160);}
    throw Error(msg);
};
const requests=()=>{
    const p=path.join(dir,"requests.jsonl");
    return fs.existsSync(p)?fs.readFileSync(p,"utf8").trim().split(/\r?\n/).filter(Boolean).map(s=>JSON.parse(s)):[];
};
const save=()=>fs.writeFileSync(path.join(dir,"receipts.json"),JSON.stringify(receipts,null,2));
async function shot(name,selector) {
    if(selector)await loc(selector).first().evaluate(e=>e.scrollIntoView({block:"center",behavior:"instant"}));
    await page.evaluate(()=>document.fonts.ready);await pause(200);
    const filename=activeCase+"-"+name+".png";
    await page.screenshot({path:path.join(dir,filename),animations:"disabled"});
    receipts.shots.push(filename);save();
}
async function send(text) {
    await loc("#ch-input").fill(text);
    await loc("[data-ref=send]").click();
    const domain=loc('[aria-label="确认研究领域"]');
    await domain.waitFor({timeout:900}).catch(()=>{});
    if(await domain.isVisible()){
        await domain.selectOption("security");data.domain="security";
        await click("确认并继续提交");
    }
    data.input.push(text);
}
function urls() {
    const u=new URL(page.url()), pid=u.searchParams.get("project"), cid=u.searchParams.get("conversation");
    assert(pid&&cid,page.url());
    const root="/api/projects/"+pid, chat=root+"/conversations/"+cid;
    return {root,chat,pid,cid};
}
async function record(label) {
    const {root,chat,pid,cid}=urls();
    const [{messages},{papers},{entries}]=await Promise.all([get(chat+"/messages?tail=true"),get(root+"/papers"),get(root+"/call-audit?limit=100")]);
    const msg=messages.filter(m=>m.direction_discovery).at(-1), snap=msg.direction_discovery;
    const saved=await get(chat+"/messages/"+msg.message_id+"/sources");
    const network=entries.filter(e=>e.event==="network");
    const item={label,pid,cid,mid:msg.message_id,state:snap.status,problems:snap.problems,
        papers:papers.map(p=>[p.paper_id,p.doi]), teams:(snap.teams||[]).map(t=>[t.name,t.source_url]),
        challenges:snap.official_challenges?.status, requests:requests().length, network:network.map(a=>
            ({id:a.id,kind:a.kind,name:a.name,status:a.http_status,ms:a.elapsed_ms,outcome:a.outcome})),
        models:entries.filter(e=>e.kind==="model").length,
        candidates:snap.candidates.map(c=>{
            const current=saved.papers[c.id], result=current?.evaluation;
            return {id:c.id,title:c.work.title,reason:c.reason,role:c.role,scope:c.scope,year:c.work.year,
                focusLocated:!c.focus_excerpt || c.abstract.includes(c.focus_excerpt.text),hasFocus:!!c.focus_excerpt,
                venue:c.work.venue,url:c.work.source_url,provider:c.work.relation_url,doi:c.work.doi,
                preprint:c.work.preprint_doi, original:c.at_recommendation?.status_label,
                paper_id:current?.paper_id,status:current?.status,revision:current?.revision,
                yearNow:result?.year,ccf:result?.ccf?.label,kind:result?.kind,form:result?.ccf?.applicability?.status,
                pending:current?.reason};
        }), saved:saved.saved&&{revision:saved.saved.revision,choices:saved.saved.choices,reason:saved.saved.reason,
            imports:saved.saved.imports,saved_at:saved.saved.saved_at}};
    data.events.push(item);
    console.log(activeCase,label,item.state,item.candidates.length,"results,",item.papers.length,"saved,",item.requests,"HTTP");
    assert(item.candidates.every(c=>c.focusLocated));
    assert.equal(item.models,0);save();return item;
}
async function reset() {
    if(page)await page.close();
    page=await browser.newPage({viewport:desktop,locale:"zh-CN"});
    page.setDefaultTimeout(14000);
    page.on("pageerror",e=>receipts.errors.push(e.message));
    page.on("response",r=>{if(r.status()>=400&&r.url().includes("/api/"))receipts.errors.push([r.status(),r.url().replace(base,"")]);});
    await page.goto(base+"/");
}
async function ready() {
    await loc(".ds-evidence .ch-challenge-status").last().waitFor({timeout:90000});
    await until(async()=>!await loc(".ds-grade").filter({hasText:"正在核对项目书目"}).count()&&!await loc("[data-ref=send]:disabled").count(),
        "message did not settle",30000);
    await pause(300);
    let item=await record("results");
    if(!item.candidates.length&&item.state==="error"){
        await shot("00-source-error");await click("重新查找相关方向");
        await until(async()=>await loc(".ds-evidence .ch-challenge-status").count()>=2,"retry incomplete",90000);
        await loc(".ds-title").first().waitFor();
        await pause(300);item=await record("retry");
    }
    assert(item.candidates.length>=2,JSON.stringify(item.problems));
    assert.equal(item.papers.length,0);assert(item.candidates.every(c=>!c.ccf&&!c.paper_id));
    return item;
}
async function closePanel() {if(await loc("[data-ref=panelClose]").isVisible())await loc("[data-ref=panelClose]").click();}
async function open(title) {
    await closePanel();
    if(title)await loc(".ds-title").filter({hasText:title}).first().click();
    await click("查发表依据",loc(".ds-expanded"));
    await loc(".ds-body .ds-status").waitFor();
}
async function confirm() {
    await click("确认这条出处");
    await loc(".ds-body > .ce-report").waitFor();
    await until(async()=>!(await loc(".ds-grade").innerText()).includes("候选出处"),"confirm did not refresh");
}
async function submitSelection(reason,scope=page) {
    if(reason!==undefined)await loc(".ds-save textarea").fill(reason);
    const response=page.waitForResponse(r=>r.url().endsWith("/sources")&&r.request().method()==="PUT");
    await click("保存所选资料",scope);
    const result=await response;assert(result.ok(),await result.text());
    await scope.locator(".ds-saved summary").waitFor();
    await until(async()=>await btn("保存所选资料",scope).isEnabled(),"save did not settle");
    return result.json();
}
async function narrow(name) {
    await closePanel();
    await page.setViewportSize(mobile);
    await loc("#ch-input").fill("草稿保留，接着核对版本");
    const control=btn("查发表依据",loc(".ds-expanded"));
    await control.evaluate(el=>el.scrollIntoView({block:"center",behavior:"instant"}));await pause(180);
    const top=()=>loc("[data-ref=messages]").evaluate(e=>e.scrollTop);
    const before=await top();
    await shot(name+"-list");
    await control.click();
    await loc('[data-ref=panel][role=dialog]').waitFor();
    await loc(".ds-body .ds-status").waitFor();
    await shot(name+"-drawer");
    const overflow=await page.evaluate(()=>[document.documentElement,...document.querySelectorAll(".ds-detail,.ds-body,.ds-evidence,.ds-comparison")].filter(e=>e.clientWidth).map(e=>[e.className,e.scrollWidth-e.clientWidth]));
    await closePanel();await pause(180);
    data.narrow={before,after:await top(),focus:await control.evaluate(e=>document.activeElement===e),
        draft:await loc("#ch-input").inputValue(),overflow};
    await shot(name+"-returned");
    assert(data.narrow.focus);assert(Math.abs(before-data.narrow.after)<2);
    assert.equal(data.narrow.draft,"草稿保留，接着核对版本");assert(overflow.every(e=>e[1]<2));
    await loc("#ch-input").fill("");await page.setViewportSize(desktop);
}

async function privacy() {
    const count=requests().length;
    await click("我只有专业，还没想好方向");await send("我学信息安全，还没想好");
    await loc(".ch-major-catalog").waitFor();
    await loc('[data-catalog-control="data"]').click();
    await loc('[data-catalog-control="app-policy-purpose"]').click();
    await shot("01-catalog");await record("browse");
    assert.equal(requests().length,count);
    await click("查这个问题的论文、团队和榜题");
    const initial=await ready();
    assert(initial.teams.length);assert.equal(initial.challenges,"not_covered");
    await shot("02-results");await open();
    await shot("03-pending");
    const first=initial.candidates[0];
    assert(!await loc(".ds-body .ce-channel").count());
    await click("自动核验外部书目");
    await until(async()=>/已完成核验|自动匹配|已保留当前/.test(await loc(".ds-detail .ds-feedback").innerText()),"lookup unresolved",65000);
    await shot("04-crosscheck");
    await record("verified");
    await closePanel();
    const after=requests().length;
    const selects=loc(".ds-filters select");
    const filters=[];
    for(const pos of [0,1]){
        await selects.nth(pos).selectOption({index:1});
        filters.push({key:await selects.nth(pos).inputValue(),shown:await loc(".ds-title").allTextContents()});
        assert(filters.at(-1).shown.length&&filters.at(-1).shown.length<initial.candidates.length);
        await selects.nth(pos).selectOption("");
    }
    data.filters=filters;
    await loc(".ds-paper input").nth(0).check();await loc(".ds-paper input").nth(1).check();
    await click("比较两篇论文");
    assert.equal(await loc(".ds-pair").count(),6);
    if(initial.candidates.slice(0,2).some(c=>c.hasFocus))assert.match(await loc(".ds-comparison").innerText(),/摘要原文/);
    await shot("05-compare",".ds-comparison");
    await click("收起比较");
    await loc(".ch-team-evidence input").first().check();
    await shot("06-three-sources",".ds-support");
    const reason="先对照两篇对隐私政策的数据用途和共享范围的定义。";
    const save1=await submitSelection(reason);
    assert.equal(save1.papers.length,2);assert.equal(save1.teams.length,1);
    const save2=await submitSelection();assert(save2.repeated);
    const saved=await record("repeat-save");
    assert.equal(saved.papers.length,2);
    assert(saved.papers.some(p=>p[1]===first.doi));
    await page.reload();await loc(".ds-saved summary").waitFor();
    assert.equal(await loc(".ds-save textarea").inputValue(),reason);
    assert.equal(await loc(".ds-paper input:checked").count(),2);
    await loc(".ds-saved summary").click();await shot("07-reopened",".ds-saved");
    await record("reopened");
    await click("接着看这篇");await loc(".ds-abstract").first().waitFor();await shot("08-read");
    await click("作者与团队",loc(".ds-tabs"));await loc(".ds-team").first().waitFor();await shot("09-people");
    await narrow("10-mobile");
    assert.equal(requests().length,after);
}
async function free() {
    const n=requests().length;
    await send("我想分析隐私政策，每周五小时");
    await btn("查找相关方向").waitFor();await record("offer");assert.equal(requests().length,n);
    await click("查找相关方向");const first=await ready();
    assert.equal(first.challenges,"not_covered");assert((await loc(".ds-next").innerText()).includes("五小时"));
    await shot("01-natural");await shot("02-local-time",".ds-next");
    assert(requests().slice(n).every(r=>!JSON.stringify(r).match(/五小时|每周|海洋|ocean/i)));
}
async function android(){
    await send("帮我找 Android 权限变化的研究方向");
    const first=await ready();await shot("01-results");
    async function checkJournalLinks(doi){
        if(!doi)return;
        const links=await loc(".ds-journal-links a").evaluateAll(els=>els.map(el=>decodeURI(el.href)));
        assert.deepEqual(links,["https://doi.org/"+doi,"https://api.crossref.org/works/"+doi]);
    }
    let n=requests().length;
    if(mode==="replay"){
        await open("Survey");await click("自动核验外部书目");
        await closePanel();
        await click("看谁还在做");
        await until(async()=>/已自动匹配/.test(await loc(".ds-grade").innerText()),"background lookup did not refresh");
        assert(await loc('.ds-tabs [aria-pressed=true]').innerText()==="作者与团队");
        assert.equal(requests().length,n+2);n=requests().length;
        const matched=await record("late-result-with-drawer-closed");
        assert(!matched.papers.length);
        await click("发表依据",loc(".ds-tabs"));
        await loc(".ds-body > .ce-report").waitFor();
        await shot("01-auto");
        const year=loc('[aria-label="期刊评价年份"]');
        assert.equal(await year.inputValue(),"2024");
        assert((await loc(".ds-body > .ce-report").innerText()).includes("缺少该刊 2024 年"));
        await shot("02-year-missing",".ds-body > .ce-report .ce-controls");
        await year.selectOption("2021");
        await loc(".ce-metric").filter({hasText:"2021-fixture"}).first().waitFor();
        assert.equal(await loc(".ds-body > .ce-report .ce-metric").count(),4);
        await checkJournalLinks("10.5555/replay-1");
        assert.match(await loc(".ds-body > .ce-report").innerText(),/Q2[\s\S]+Q3/);
        await shot("03-synthetic",".ds-body > .ce-report .ce-metric:nth-of-type(3)");
        await year.selectOption("2022");
        await loc(".ce-metric").filter({hasText:"2022-fixture"}).waitFor();
        assert(!(await loc(".ds-body > .ce-report").innerText()).includes("2021-fixture"));
        await closePanel();
        for(const [index,text] of [[0,"Short paper:"],[1,"Android app permission evolution"],[2,"Android permissions across versions · REPLAY"]]){
            const title=index===2?/^Android permissions across versions/:text;
            await open(title);await confirm();
            const result=await loc(".ds-body > .ce-report").innerText();
            assert(result.includes(["短文不适用","预印本不适用","Workshop不适用"][index]),result);
            await shot("04-excluded-"+index);
            await closePanel();
        }
        const checked=await record("replay-exclusions");
        const target=checked.candidates.find(c=>c.title.includes("Survey"));
        const entry=loc(".ds-paper").filter({hasText:target.title});
        await entry.locator(".ds-title").click();await entry.locator("input").check();
        const clue=(await submitSelection("隔离回放，核对原件版本")).imports[0].paper_id;
        const original=fs.readFileSync(path.join(dir,"fixture.pdf"));
        const digest=require("node:crypto").createHash("sha256").update(original).digest("hex");
        const root=base+urls().root;
        const upload=await page.request.post(root+"/upload-paper",{multipart:{
            file:{name:"replay.pdf",mimeType:"application/pdf",buffer:original},
            title:"Fictional Android study (replay)",request_id:"controlled-pdf-001"}});
        assert(upload.ok(),await upload.text());
        const pdf=(await upload.json()).paper_id;
        const bound=await page.request.post(root+"/discovery/link-pdf",{data:{
            clue_id:clue,pdf_id:pdf,expected_revision:0}});
        assert(bound.ok(),await bound.text());
        await page.reload();
        await loc(".ds-saved summary").waitFor();await entry.locator(".ds-title").click();
        await click("接着看这篇",entry);
        const read=await loc(".ds-pdf").innerText();
        assert(read.includes(digest.slice(0,12)) && read.includes("暂无项目阅读记录"));
        await shot("05-pdf-scope");
        const preview=page.waitForResponse(r=>r.url().includes("/pdf/preview?version="+digest));
        await click("打开已绑定 PDF");
        const pdfResponse=await preview;
        assert(pdfResponse.ok());
        assert.equal(pdfResponse.headers()["x-pdf-version"],digest);
        assert(original.equals(await pdfResponse.body()));
        await loc("[data-ref=pdfBody] canvas").first().waitFor();
        assert(await loc("[data-ref=pdfQuote]").isHidden());
        await shot("06-bound-file");await closePanel();
        await open(target.title);
        await loc(".ds-body > .ds-fold > summary").filter({hasText:"身份匹配依据"}).click();
        await click("拒绝全部候选");
        await until(async()=>!(await loc(".ds-grade").innerText()).includes("CCF A"),"stale PDF grade");
        await closePanel();await submitSelection("更新理由，保留同一个原件");
        const final=await page.request.get(root+"/papers/"+pdf+"/pdf/preview?version="+digest);
        assert(final.ok() && original.equals(await final.body()));
        data.pdf={clue,pdf,digest,bytes:original.length,originalUnchanged:true,noInventedQuote:true};
        await record("replay-pdf");
    }else{
        const article=first.candidates.find(c=>c.venue==="IEEE Access")||first.candidates.find(c=>/journal|transactions/i.test(c.venue));
        const main=first.candidates.find(c=>c.doi==="10.1145/2420950.2420956");
        if(main){
            await open(main.title);await confirm();
            await shot("02-acsac");await record("confirmed-conference");
        }
        assert(article,"No journal found, inspect real results");
        await open(article.title);await shot("03-journal-candidate");await confirm();
        await loc(".ds-body > .ce-report .ce-metric").first().waitFor();
        assert.equal(await loc(".ds-body > .ce-report .ce-metric").count(),4);
        const yr=await loc('[aria-label="期刊评价年份"]').inputValue();
        await checkJournalLinks(article.doi);
        assert.equal(yr,String(article.year));assert((await loc(".ds-body > .ce-report").innerText()).includes("尚未导入"));
        const confirmed=await record("journal-confirmed");assert.equal(confirmed.papers.length,0);
        await shot("04-journal-verified");await shot("05-journal-gaps",".ds-body > .ce-report .ce-metric:nth-of-type(4)");
        await closePanel();await loc(".ds-expanded input").check();await submitSelection("先核对应用版本与权限请求的观察范围。");
        await page.reload();await loc(".ds-saved summary").waitFor();
        await open(article.title);
        const saved=await record("journal-reopened");assert.equal(saved.papers.length,1);
        assert.equal(saved.candidates.find(c=>c.id===article.id).kind,"journal");
        await shot("06-journal-reopened");
    }
    assert.equal(requests().length,n);
}

async function image() {
    await send("我学信息安全，想知道图片和文字放在一起时，系统怎么识别内容风险。帮我找方向。");
    const first=await ready();await shot("01-results");
    const n=requests().length;
    const work=first.candidates.find(c=>/The Hateful Memes Challenge: Detecting/i.test(c.title));
    assert(work,"No NeurIPS result; inspect actual response");
    assert(!work.doi?.startsWith("10.48550/"));
    await open(work.title);
    assert(!await loc(".ds-body .ce-channel").count());
    await shot("02-pending");await confirm();
    const confirmed=await record("conference-confirmed");
    assert.equal(confirmed.papers.length,0);
    assert.equal(confirmed.candidates.find(c=>c.id===work.id).form,"eligible");
    assert.match(await loc(".ds-grade").innerText(),/CCF A 类.*人工智能目录节选.*Full paper/);
    const release=loc('.ds-body > .ce-report .ce-channel > a').filter({hasText:/CCF 发布说明/});
    assert.match(await release.getAttribute("href"),/^https:\/\/www\.ccf\.org\.cn\/Academic_Evaluation\/By_category\//);
    await shot("03-confirmed");
    const editions=loc('.ds-body > .ce-report [aria-label="CCF 目录版本"]');
    const edition=await editions.inputValue();
    await editions.selectOption("ccf-7-2026-public-copy");
    await until(async()=>/当前已收录目录未匹配/.test(await loc(".ds-body > .ce-report").innerText()),"wrong old edition");
    await shot("03a-old-edition");
    await editions.selectOption(edition);
    await until(async()=>/CCF A 类/.test(await loc(".ds-body > .ce-report").innerText()),"edition did not reset");
    data.editionSwitch={previous:"ccf-7-2026-public-copy",restored:edition};
    await closePanel();await loc(".ds-expanded input").check();
    await submitSelection("先读图文单独呈现和合在一起的对照例子。");
    await record("saved");
    await open(work.title);
    await loc(".ds-fold > summary").filter({hasText:"更正发表出处"}).click();
    // Deliberately clear the current type to test revocation, then re-adopt the source.
    await loc('.ds-form [name="work_type"]').selectOption("unknown");
    await shot("04-correction",".ds-form");
    await click("保存更正");
    await until(async()=>/已更正/.test(await loc(".ds-detail .ds-feedback").innerText()),"correction failed");
    const revised=await record("type-cleared");
    assert(!/CCF A/.test(await loc(".ds-grade").innerText()));
    assert(!/CCF A/.test(await loc(".ds-body > .ce-report").innerText()));
    assert.equal(revised.candidates.find(c=>c.id===work.id).kind,"unknown");
    await shot("05-cleared");
    await loc("[data-history] > summary").click();
    await loc("[data-history] .ds-fold > summary").filter({hasText:"历史版本 1"}).click();
    const previous=loc("[data-history] .ds-fold[open] .ce-channel");
    assert((await previous.innerText()).includes("CCF A 类"));
    await shot("06-history","[data-history] .ds-fold[open]");
    await loc("[data-history] > summary").click();
    await loc(".ds-body > .ds-fold > summary").filter({hasText:"身份匹配依据"}).click();
    await loc(".ds-body .ds-fold .ds-fold > summary").filter({hasText:"OpenAlex"}).first().click();
    await click("确认关联这条记录");
    await until(async()=>/CCF A/.test(await loc(".ds-grade").innerText()),"re-adopt");
    await page.reload();await loc(".ds-saved summary").waitFor();await open(work.title);
    await shot("07-reopened");
    const end=await record("re-adopted-reopened");
    assert.equal(end.papers.length,1);assert.equal(end.candidates.find(c=>c.id===work.id).form,"eligible");
    await narrow("08-mobile");
    assert.equal(requests().length,n);
}
async function visit(link,expected){
    const url=await link.getAttribute("href");
    assert(url.startsWith(expected),url);
    const row={url,responses:[]},start=Date.now();
    data.opened.push(row);
    const observe=r=>{
        if(r.request().isNavigationRequest() && r.url().startsWith("https://"))
            row.responses.push({host:new URL(r.url()).host,status:r.status(),type:r.headers()["content-type"],ms:Date.now()-start});
    };
    page.context().on("response",observe);
    let popup;
    try{
        [popup]=await Promise.all([page.waitForEvent("popup",{timeout:30000}),link.click()]);
        if(url.startsWith("https://people.njit.edu/")){
            const role=popup.getByText("Professor, Computer Science",{exact:true}).first();
            await role.waitFor({timeout:15000});row.position=await role.innerText();
        }
        await popup.waitForLoadState("domcontentloaded",{timeout:20000});
        row.title=await popup.title();
        row.destination=new URL(popup.url()).hostname;
        if(row.destination==="tw.njtech.edu.cn" || row.destination==="cpp.cau.edu.cn"){
            const table=popup.locator("tr").filter({hasText:"XA-202613"}).last();
            if(await table.count())row.table=(await table.innerText()).trim().slice(0,160);
        }
    }catch(e){row.failure=e.name;}
    finally{page.context().off("response",observe);if(popup)await popup.close();save();}
}
async function snapshot(){
    return (await get(urls().chat+"/messages?tail=true")).messages.filter(m=>m.direction_discovery).at(-1).direction_discovery;
}
async function result(){
    await loc(".ds-evidence .ch-challenge-status").last().waitFor({timeout:90000});
    await until(async()=>!await loc("[data-ref=send]:disabled").count(),"sending");
    await pause(400);return record("results");
}
async function author(){
    await send("我学信息安全，想了解钓鱼网站识别，帮我找找相关方向。");
    const initial=await result(), snap=await snapshot(), before=requests().length;
    data.opened=[];
    const options=snap.candidates.flatMap((c,j)=>c.authors.map((a,i)=>({a,c,i,j}))).filter(x=>x.a.id);
    const {a,c,i,j}=options.filter(x=>x.i>0 && x.j===Number(process.env.SRA_AUTHOR_PAPER||3)).sort((x,y)=>options.filter(t=>t.a.id===y.a.id).length-options.filter(t=>t.a.id===x.a.id).length)[0];
    data.selected={name:a.name,id:a.id,index:i,title:c.work.title,source:c.work.relation_url,authors:c.authors};save();
    const large=snap.candidates.findIndex(p=>p.authors.length>3);
    if(large>=0){
        await loc(".ds-title").nth(large).click();
        await click("看谁还在做",loc(".ds-expanded"));
        assert.equal(await loc(".ds-author:visible").count(),3);
        await loc(".ds-body details").filter({hasText:"其余"}).locator("summary").click();
        data.expanded=await loc(".ds-author:visible").count();
        assert.equal(data.expanded,snap.candidates[large].authors.length);
        await click("阅读",loc(".ds-tabs"));await click("作者与团队",loc(".ds-tabs"));
        await closePanel();
    }
    const title=loc(".ds-title").nth(j);
    if(!await loc(".ds-expanded .ds-title").filter({hasText:c.work.title}).count())await title.click();
    await page.setViewportSize(mobile);
    const draft="保留我的阅读笔记";
    await loc("#ch-input").fill(draft);
    const trigger=btn("看谁还在做",loc(".ds-expanded"));
    await trigger.scrollIntoViewIfNeeded();
    const offset=()=>trigger.evaluate(e=>e.getBoundingClientRect().top);
    const top=await offset();
    await trigger.click();
    const more=loc(".ds-body details").filter({hasText:"其余"}).locator("summary");
    if(await more.count())await more.click();
    const row=loc(".ds-author").nth(i);
    await row.waitFor();
    assert.match(await row.innerText(),new RegExp(a.id.split("/").at(-1)));
    data.layout=await page.evaluate(()=>[document.documentElement,...document.querySelectorAll(".ds-body,.ds-author")].map(e=>[e.scrollWidth,e.clientWidth]));
    assert(data.layout.every(([w,l])=>w<=l+1));
    await shot("authors", ".ds-author");
    await closePanel();await until(()=>trigger.evaluate(e=>e===document.activeElement),"focus");
    data.positionShift=Math.abs((await offset())-top);assert(data.positionShift<=2);
    assert.equal(await loc("#ch-input").inputValue(),draft);
    await page.setViewportSize(desktop);await trigger.click();
    if(i>=3)await more.click();
    assert.equal(requests().length,before);
    await click("查这位作者的相关论文",row);
    await loc(".ds-author-origin").waitFor({timeout:60000});await pause(600);
    const next=await record("by-author"), follow=await snapshot();
    data.proof=follow.candidates.map(p=>({title:p.work.title,url:p.work.relation_url,authors:p.authors}));
    save();
    assert.equal(next.requests,before+1);
    assert.equal(requests().at(-1).params.filter,"authorships.author.id:"+a.id.split("/").at(-1));
    assert(next.candidates.length>0&&next.candidates.length<=3);
    assert(data.proof.every(p=>p.authors.some(x=>x.id===a.id)&&p.title!==c.work.title));
    assert.equal(await loc("#ch-input").inputValue(),draft);
    await shot("works",".ds-author-origin");
    const last=loc(".ds-evidence").last();
    await click("查发表依据",last.locator(".ds-expanded"));
    await loc(".ds-body .ds-status").waitFor();
    await visit(loc(".ds-body a").filter({hasText:"打开原始论文出处"}).first(),"http");
    await closePanel();
    await last.locator(".ds-papers input[type=checkbox]").first().check();
    const a1=await submitSelection(undefined,last),a2=await submitSelection(undefined,last);
    assert(a2.repeated && a1.revision===a2.revision);data.repeated=true;
    await page.reload();
    await last.locator(".ds-saved summary").waitFor();
    const reopened=await record("reopen");
    assert.equal(reopened.papers.length,1);assert(reopened.candidates[0].paper_id);
    await click("返回原论文");
    await loc(".ds-expanded .ds-title").filter({hasText:c.work.title}).waitFor();
    assert.equal(requests().length,next.requests);
}
const sidePanel=()=>loc("[data-ref=directionSource]");
const jumps=()=>loc(".ds-counts button");
async function energy(){
    data.opened=[];
    await send("我是信息安全专业的，几个地区不想把居民的用电明细集中起来，还能一起预测用电量吗？帮我找个方向。");
    const first=await result(), side=sidePanel(), initial=await snapshot();
    assert(first.candidates.length>0);assert.equal(first.teams.length,1);
    assert.match(await jumps().nth(2).innerText(),/XA-202613/);
    await jumps().nth(1).click();
    assert.match(await side.innerText(),/图 2、图 3[\s\S]*2023 年 5 月[\s\S]*2024 年 1 月/);
    await shot("group",".ds-question");
    await visit(side.locator('a').first(),"https://www.sigs.tsinghua.edu.cn/");
    for(const w of initial.teams[0].works){
        await visit(side.getByRole("link",{name:w.title}),"https://doi.org/"+w.doi);
        await visit(side.locator('a[href^="https://api.crossref.org/"]').nth(initial.teams[0].works.indexOf(w)),"https://api.crossref.org/works/"+w.doi);
    }
    await closePanel();await jumps().nth(2).click();
    assert.match(await side.innerText(),/5 月 30 日至 6 月 30 日[\s\S]*6 月 23 日/);
    await shot("call",".ds-question");
    await visit(side.locator('a').nth(0),"https://tw.njtech.edu.cn/");
    assert.match(data.opened.at(-1).table,/XA-202613[\s\S]*国网山东省电力公司经济技术研究院/);
    await visit(side.locator('a').nth(1),"https://cpp.cau.edu.cn/");
    await closePanel();
    for(const css of [".ds-expanded",".ch-team-evidence",".ch-challenge-card"])await loc(css+" input").first().check();
    const a=await submitSelection(),b=await submitSelection();
    assert(b.repeated);
    for(const k of ["papers","teams","challenges"])assert.equal(a[k].length,1);
    data.saved={team:a.teams[0],challenge:a.challenges[0]};
    await page.reload();await loc(".ds-saved summary").waitFor();
    assert.equal(await loc(".ds-evidence input:checked").count(),3);
    const reopened=await record("reopen");
    assert.equal(reopened.papers.length,1);assert.equal(requests().length,first.requests);
    const {requirements}=await get(urls().root+"/discovery/materials");
    assert.equal(requirements.length,1);assert.equal(requirements[0].topic_number,"XA-202613");
    assert.equal((await get("/api/discovery/objects?followed=true")).objects.length,0);
}
async function catalogEnergy(){
    const n=requests().length;
    await click("我只有专业，还没想好方向");await send("我学信息安全，还没想好");
    const catalog=loc(".ch-major-catalog");await catalog.waitFor();
    await click("查看全部 12 个方向",catalog);
    const choose=id=>loc('[data-catalog-control="'+id+'"]').click();
    await choose("media");await choose("image-text-content-risk");
    await choose("data");await choose("regional-load-forecast");
    assert.equal(requests().length,n);
    await click("查这个问题的论文、团队和榜题",catalog);
    const item=await result();
    assert.equal((await snapshot()).selected_question.id,"regional-load-forecast");
    assert.equal(item.teams.length,1);assert.match(await jumps().nth(2).innerText(),/XA-202613/);
    assert.equal(requests()[n].params.search,"federated learning load forecasting");
}
async function control(){
    data.opened=[];
    const n=requests().length;
    await send("我想知道同一个安卓应用更新之后，申请的权限会不会变多");
    await click("查找相关方向");
    const item=await result(), side=sidePanel();
    assert.equal(item.challenges,"not_covered");assert.equal(item.teams.length,0);
    assert.match(await loc(".ch-challenge-status").innerText(),/已收录榜题中暂无直接匹配/);
    await jumps().filter({hasText:"Iulian Neamtiu"}).click();
    assert.match(await side.innerText(),/University of California, Riverside[\s\S]*NJIT/);
    await shot("person",".ds-question");
    for(const [i,base] of ["https://web.njit.edu/","https://people.njit.edu/","https://web.njit.edu/"].entries())
        await visit(side.locator("a").nth(i),base);
    assert(requests().slice(n).every(r=>/Android/.test(JSON.stringify(r.params))));
}
async function subjects(){
    await send("我学信息安全，想知道图片和文字放在一起时，系统怎么识别内容风险。帮我找方向。");
    await result();
    await jumps().nth(2).click();
    assert.match(await sidePanel().innerText(),/第 16 题[\s\S]*8 月 5 日前/);
    await closePanel();const n=requests().length;
    await send("我想分析隐私政策，每周五小时");await click("查找相关方向");
    await until(async()=>await loc(".ds-evidence .ch-challenge-status").count()===2,"privacy",90000);
    const item=await record("privacy");
    assert.equal(item.challenges,"not_covered");assert.equal(item.teams[0][0],"Usable Privacy Policy Project");
    assert.match(await loc(".ds-evidence").last().innerText(),/五小时/);
    assert(requests().slice(n).every(r=>!/(五小时|每周|multimodal|ocean)/.test(JSON.stringify(r.params))));
    await send("我想研究海洋遥感叶绿素预测，帮我找找相关方向。");
    await until(async()=>await loc(".ds-evidence .ch-challenge-status").count()===3,"ocean",90000);
    await record("ocean");
    const last=loc(".ds-evidence").last();
    await last.locator(".ds-counts button").filter({hasText:"第 8 题"}).click();
    assert.match(await sidePanel().innerText(),/自然资源部第二海洋研究所/);
    assert(!/XA-202613|第 16 题|Iulian/.test(await last.innerText()));
}
async function merged(){
    assert.equal(mode,"live");
    await send("我学信息安全，想知道图片和文字放在一起时，系统怎么识别内容风险。帮我找方向。");
    const first=await ready(), address=page.url(), {root,chat}=urls();
    const jumps=loc(".ds-counts button"),side=loc("[data-ref=directionSource]");
    assert.equal(await jumps.count(),3);
    assert.match(await jumps.nth(1).innerText(),/Facebook AI/);
    assert.match(await jumps.nth(2).innerText(),/第 16 题.*已截止，可作选题参考/);
    const n=requests().length;
    data.opened=[];

    const paper=first.candidates.find(c=>c.url.startsWith("https://proceedings.neurips.cc/")&&c.title.includes("The Hateful Memes Challenge"));
    assert(paper,"Real target absent");
    const article=loc(".ds-paper").filter({hasText:paper.title});
    await article.locator(".ds-title").click();
    await article.locator("input").check();
    await jumps.nth(0).click();
    await side.getByText(/先看摘要里作者/).first().waitFor();
    await shot("01-paper",".ds-question");
    await visit(side.getByRole("link",{name:"打开原始论文出处"}),paper.url);
    await closePanel();
    await jumps.nth(1).click();
    await side.getByText(/本次检索命中对应论文/).waitFor();
    await shot("02-project",".ds-question");
    await visit(side.getByRole("link",{name:"打开团队项目页和关联证据"}),"https://ai.meta.com/blog/hateful-memes-challenge-and-data-set/");
    await closePanel();
    await loc(".ch-team-evidence input").check();
    await loc(".ch-challenge-card input").check();
    await jumps.nth(2).click();
    assert.equal(await side.getByText("刷新官方状态").count(),0);
    assert.match(await side.innerText(),/中国联合网络通信集团有限公司[\s\S]*8 月 5 日前[\s\S]*服务器/);
    await shot("03-call",".ch-challenge-card");
    await visit(side.getByRole("link",{name:/安徽建筑大学通知/}),"https://www.ahjzu.edu.cn/auatw/");
    await visit(side.getByRole("link",{name:/PDF 第 2 页/}),"https://youth.qau.edu.cn/userfiles/files/tw/2024/04/20240424222914.pdf#page=2");
    await click("看相关论文和团队",side);
    assert(await jumps.first().evaluate(e=>document.activeElement===e));
    const a=await submitSelection(),b=await submitSelection();
    assert(b.repeated && a.revision===b.revision);
    for(const k of ["papers","teams","challenges"])assert.equal(a[k].length,1);
    assert.equal(a.reason,"");
    await page.reload();await loc(".ds-saved summary").waitFor();
    const reopened=await record("three-saved");
    assert.equal(reopened.papers.length,1);
    assert.equal(await loc(".ds-evidence input:checked").count(),3);
    const {requirements}=await get(root+"/discovery/materials");
    assert.equal(requirements.length,1);
    assert.equal(requirements[0].origin.object_id,"challenge-2024-16");
    assert.equal((await get("/api/discovery/objects?followed=true")).objects.length,0);
    data.receipt={repeated:b.repeated,requirement:requirements[0],team:a.teams[0],revision:b.revision};
    await loc(".ds-saved summary").click();await shot("04-saved",".ds-saved");
    assert.equal(requests().length,n);
    await loc("#ch-project-new").click();
    await send("我想分析隐私政策，每周五小时");
    await click("查找相关方向");
    await loc(".ds-evidence .ch-challenge-status").waitFor({timeout:90000});
    const neg=await record("privacy");
    assert.equal(neg.challenges,"not_covered");
    assert.equal(neg.teams.length,1);assert.equal(neg.teams[0][0],"Usable Privacy Policy Project");
    assert(!/Facebook AI|第 16 题/.test(await loc(".ds-evidence").innerText()));
    assert(requests().length>n && requests().slice(n).every(r=>!/(每周|五小时|ocean|multimodal)/i.test(JSON.stringify(r))));
    const end=requests().length;
    await page.goto(address);await loc(".ds-saved summary").waitFor();
    await jumps.nth(2).click();
    await side.getByText(/人工核验高校通知/).waitFor();
    assert(!(await loc(".ds-evidence").innerText()).includes("Usable Privacy"));
    const stored=await get(chat+"/messages/"+first.mid+"/sources");
    assert.deepEqual(stored.saved.teams,a.teams);assert.deepEqual(stored.saved.challenges,a.challenges);
    assert.equal(requests().length,end);await record("returned");
}
async function run() {
    await until(async()=>{assert.equal(server.exitCode,null);try{return (await fetch(base+"/api/conversation-capabilities")).ok;}catch{return false;}}, "server not ready",90000);
    browser=await chromium.launch({channel:process.env.SRA_BROWSER_CHANNEL||"msedge",headless:true});
    receipts.browser=browser.version();
    const tasks={privacy,free,android,image,merged,author,energy,catalogEnergy,control,subjects};
    for(const name of (process.argv[4]||(mode==="live"?"privacy,free,android,image":"android")).split(",")){
        activeCase=name;data=receipts.cases[name]={input:[],events:[]};
        try{
            await reset();await tasks[name]();data.ok=true;
        }catch(e){
            data.ok=false;data.failure=e.message;
            console.error(name,e);
            if(page&&!page.isClosed())await shot("error").catch(()=>{});
            process.exitCode=1;
        }finally{save();}
    }
    assert.deepEqual(receipts.errors,[]);
    assert(requests().every(r=>(["api.openalex.org","api.crossref.org"].includes(r.target)||(r.target==="www.sio.org.cn"&&r.path==="/index.php/a/snyw/22480.html"&&receipts.cases.subjects))));
}
run().catch(e=>{console.error(e);process.exitCode=1;}).finally(async()=>{
    if(browser)await browser.close();
    server.kill();save();console.log(dir);
});
