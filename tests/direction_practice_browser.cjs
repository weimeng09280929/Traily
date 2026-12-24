// Real public bibliography with local practice content and isolated state.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {spawn,execFileSync}=require('node:child_process');
const {chromium}=require('playwright');

const output=path.resolve(process.argv[2]);
fs.mkdirSync(output,{recursive:true});
const root=fs.mkdtempSync(path.join(output,'isolated-'));
const trace=path.join(root,'outbound.jsonl');
const python=path.resolve('venv/Scripts/python.exe');
const port=process.env.SRA_PRACTICE_PORT||'8242';
const base='http://127.0.0.1:'+port;
const report={root};
const backend=String.raw`
import json, sys, uvicorn
from pathlib import Path
from urllib.parse import urlsplit
from tools.serve_local import configure, disable_live_calls
from core.invocation_audit import ACTIVE, CallLimitError
root, port = Path(sys.argv[1]), int(sys.argv[2])
configure('demo', port, root, False)
disable_live_calls(allow_bibliography=True, allow_challenges=True)
from core.tools import openalex_search, crossref_search
from core.workspace import direction_practice, official_challenges
from web.api import app
from tests.test_direction_discovery import _work, _works
real_practices = direction_practice.practice_catalog()
android = json.loads(Path('tests/fixtures/direction_practice_android.json').read_text(encoding='utf-8'))
direction_practice.practice_catalog = lambda: (*real_practices, android)

def tracked(module, purpose, key):
    original = module.http_get
    def send(url, **kwargs):
        scope = ACTIVE.get()
        entry = dict(purpose=purpose, domain=urlsplit(url).netloc, url=url,
                     query=(kwargs.get('params') or {}).get(key),
                     operation=scope.operation_id if scope else None,
                     request_id=scope.request_id if scope else None)
        if entry['query'] == 'Android app permission requests evolution releases longitudinal':
            return _works(_work('How Android apps change permissions across releases'))
        try:
            return original(url, **kwargs)
        except CallLimitError as error:
            entry['blocked_before_network'] = error.reason
            raise
        finally:
            with (root / 'outbound.jsonl').open('a', encoding='utf-8') as log:
                log.write(json.dumps(entry, ensure_ascii=False) + '\n')
    module.http_get = send

tracked(openalex_search, 'bibliography', 'search')
tracked(crossref_search, 'bibliography', 'query.bibliographic')
tracked(official_challenges, 'official_challenge_status', None)
uvicorn.run(app, host='127.0.0.1', port=port, log_level='warning')
`;
const server=spawn(python,['-c',backend,root,port],{windowsHide:true,stdio:['ignore','pipe','pipe']});
const log=fs.createWriteStream(path.join(output,'server.log'));
server.stdout.pipe(log,{end:false});server.stderr.pipe(log,{end:false});
const audit=()=>fs.existsSync(trace)?fs.readFileSync(trace,'utf8').trim().split('\n').map(JSON.parse):[];
async function json(response){const text=await response.text();assert.ok(response.ok(),text);return JSON.parse(text);}

async function run(){
    for(let i=0;i<100;i++){
        if(server.exitCode!==null)throw Error('Server exited');
        try{if((await fetch(base+'/api/conversation-capabilities')).ok)break;}catch{}
        if(i===99)throw Error('Server unavailable');
        await new Promise(resolve=>setTimeout(resolve,250));
    }
    const browser=await chromium.launch({channel:'msedge',headless:true});
    try{
        const context=await browser.newContext({viewport:{width:1500,height:1490}});
        const page=await context.newPage(), errors=[];
        page.on('pageerror',e=>errors.push(e.message));
        const send=async words=>{
            await page.locator('#ch-input').fill(words);
            await page.locator('[data-ref="send"]').click();
        };
        const address=()=>new URL(page.url()).searchParams;
        const project=()=>base+'/api/projects/'+address().get('project');
        const chat=()=>project()+'/conversations/'+address().get('conversation');
        const rows=async()=> (await json(await page.request.get(chat()+'/messages?tail=true'))).messages;
        const responseFor=async (tag, title)=>{
            const result=page.locator('.ch-message-assistant').filter({
                has:page.locator('.ch-question-result').getByRole('heading',{name:title,exact:true}),
            });
            await result.locator('.ch-challenge-status').waitFor({timeout:65000});
            const message=(await rows()).find(m=>m.direction_discovery?.selected_question?.id===tag ||
                (!tag && m.direction_discovery?.practice?.id==='policy-location' && m.direction_discovery?.official_challenges));
            assert.ok(message);
            return {result,message};
        };
        const events=message=>audit().filter(record=>record.request_id===message.request_id&&!record.blocked_before_network)
            .map(record=>({...record,message_id:message.message_id}));
        const screenshot=name=>page.screenshot({path:path.join(output,name+'.png')});
        const position=locator=>locator.evaluate(element=>{
            const holder=element.closest('.ch-messages');
            holder.scrollTop+=element.getBoundingClientRect().top-holder.getBoundingClientRect().top-8;
        });
        const choose=async (group,item)=>{
            const catalog=page.locator('.ch-major-catalog').last();
            await catalog.locator('[data-catalog-control="'+group+'"]').click();
            await catalog.locator('[data-catalog-control="'+item+'"]').click();
            await catalog.getByRole('button',{name:'查这个问题的论文、团队和榜题',exact:true}).click();
        };
        const close=()=>page.locator('[data-ref="panelClose"]').click();
        const select=async label=>page.getByRole('button',{name:label,exact:true}).click();
        const source=page.locator('[data-ref="directionSource"]');
        const newest=()=>page.locator('.ch-practice').last();
        const readState=url=>page.request.get(url).then(json);
        const observation='隐私练习验收 1212。A 写了 GPS 和 IP，B 写了个性化内容与广告。两段的接收方还需要对照完整政策。';
        await page.goto(base+'/');
        await select('我只有专业，还没想好方向');
        await send('我是信息安全专业，大二，还没想好做什么。');
        await page.getByRole('heading',{name:'信息安全研究方向'}).waitFor();
        assert.deepEqual(audit(),[]);
        await choose('data','app-policy-purpose');
        const privacy=await responseFor('app-policy-purpose','App 的隐私政策有没有讲清数据用途？');
        const snapshot=privacy.message.direction_discovery;
        assert.ok(snapshot.candidates.length);
        assert.equal(snapshot.official_challenges.status,'not_covered');
        report.privacy={events:events(privacy.message),work:snapshot.candidates[0].work,exercise:snapshot.practice};
        const assertQuery=(records,query)=>{
            assert.ok(records.length);
            assert.ok(records.every(x=>x.purpose==='bibliography' && x.query===query));
        };
        assertQuery(report.privacy.events,'mobile app privacy policy data practices disclosure analysis');
        const savedAddress=page.url(), practiceUrl=chat()+'/messages/'+privacy.message.message_id+'/practice';
        await position(privacy.result);
        await screenshot('01-results');
        await select('读一段原文，开始对照');
        await source.getByRole('heading',{name:/MAPS/}).waitFor();
        assert.match(await source.getByRole('link',{name:'打开定位原文'}).getAttribute('href'),/#page=4$/);
        const openLink=async link=>{
            const target=new URL(await link.getAttribute('href'));
            const start=Date.now(), responses=[];
            const observed=response=>{
                if(response.request().isNavigationRequest() && new URL(response.url()).hostname===target.hostname)
                    responses.push({status:response.status(),type:response.headers()['content-type'],ms:Date.now()-start});
            };
            context.on('response',observed);
            const event=page.waitForEvent('popup');
            await link.click();
            const tab=await event;
            try{
                await tab.waitForLoadState('domcontentloaded',{timeout:20000});
                return {url:tab.url(),title:await tab.title(),responses};
            }catch(error){return {url:tab.url(),error:error.message,responses};}
            finally{context.off('response',observed);await tab.close();}
        };
        report.originals={reading:await openLink(source.getByRole('link',{name:'打开定位原文'}))};
        report.originals.publication=await openLink(source.getByRole('link',{name:'查看出版页与下载入口'}));
        let card=newest();
        await card.getByRole('link',{name:'打开出处 A',exact:true}).waitFor();
        await card.getByText(/前一句介绍按所在地区提供的天气服务/).first().waitFor();
        await position(card);
        await screenshot('02-reading-and-comparison');
        await close();
        report.originals.a=await openLink(card.getByRole('link',{name:'打开出处 A',exact:true}));
        report.originals.b=await openLink(card.getByRole('link',{name:'打开出处 B',exact:true}));
        await card.getByRole('textbox',{name:'A · 提到哪类数据？',exact:true}).fill('GPS 或 IP 地址');
        await card.getByRole('textbox',{name:'B · 写明了什么用途？',exact:true}).fill('个性化内容和广告');
        await select('引用A原文');await select('引用B原文');
        await card.getByRole('textbox',{name:'我的观察',exact:true}).fill(observation);
        const failRoute=route=>route.request().method()==='PUT' ?
            route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({detail:'离线保存故障回放'})}) : route.continue();
        await page.route('**/messages/*/practice',failRoute);
        await select('保存我的观察');
        await card.getByText(/当前输入已保留/).waitFor();
        assert.equal(await card.getByRole('textbox',{name:'我的观察',exact:true}).inputValue(),observation);
        await page.unroute('**/messages/*/practice',failRoute);
        assert.equal((await readState(practiceUrl)).observation,null);
        const save=async ()=>{
            const response=page.waitForResponse(r=>r.url().endsWith('/practice')&&r.request().method()==='PUT');
            await select('保存我的观察');
            return json(await response);
        };
        const first=await save();
        assert.equal(first.observation.observation,observation);
        assert.equal(first.observation.sides[0].citation,snapshot.practice.materials[0].excerpt);
        assert.equal(first.observation.sides[1].citation,snapshot.practice.materials[1].excerpt);
        await page.reload();await select('继续这份对照');
        await card.getByRole('textbox',{name:'我的观察',exact:true}).waitFor();
        assert.equal(await card.getByRole('textbox',{name:'我的观察',exact:true}).inputValue(),observation);
        await card.getByText('已恢复上次保存的观察与引文。',{exact:true}).waitFor();
        await page.setViewportSize({width:1500,height:1680});
        await position(card);
        await screenshot('03-restored-observation');
        await select('继续观察');
        assert.ok(await card.getByRole('textbox',{name:'我的观察',exact:true}).evaluate(el=>el===document.activeElement));
        await page.setViewportSize({width:390,height:850});
        assert.equal(await card.locator('.ch-practice-originals').evaluate(el=>getComputedStyle(el).gridTemplateColumns.split(' ').length),1);
        await card.getByRole('textbox',{name:'我的观察',exact:true}).fill(observation+' 我还想核对地区版本。');
        await save();await save();
        await page.setViewportSize({width:1500,height:1680});
        await select('缩小问题范围');
        await card.getByRole('textbox',{name:'收窄后的范围'}).fill('只看位置数据是否用于提供天气服务');
        await select('保存收窄范围');
        await card.getByText(/已保存的范围/).waitFor();
        await select('形成候选研究问题');
        await card.getByText('参考题目，可结合你的观察修改',{exact:true}).waitFor();
        await card.getByRole('textbox',{name:'候选题目'}).waitFor();
        await card.getByRole('textbox',{name:'候选题目'}).fill('同类天气 App 怎样在政策中说明位置数据用于天气服务？');
        await select('保存候选草稿');
        await card.getByText('已保存。',{exact:true}).waitFor();
        await position(card);
        await screenshot('04-candidate-draft');
        const draft=await readState(practiceUrl);
        assert.equal(draft.applied_item_id,null);
        await page.locator('[data-ref="formalProgress"]').getByText(/研究问题尚未确认/).waitFor();
        assert.deepEqual(audit().map(x=>x.request_id),report.privacy.events.map(x=>x.request_id));
        await select('返回对照');await select('打开候选研究问题');
        await card.getByRole('button',{name:'确认这个研究问题',exact:true}).click();
        await card.getByText('已确认到正式研究问题。',{exact:true}).waitFor();
        report.student={first,edited:draft,applied:(await readState(practiceUrl)).applied_item_id,mobile:true,failedSaveReplay:true};

        const newChat=()=>page.locator('#ch-project-new').click();
        await newChat();await send('我学信息安全。');
        await page.getByRole('heading',{name:'信息安全研究方向'}).waitFor();
        await choose('software','android-permission-evolution');
        const android=await responseFor('android-permission-evolution','同一个开源应用更新前后，申请的权限有什么变化？');
        const androidUrl=chat()+'/messages/'+android.message.message_id+'/practice';
        await select('读一段原文，开始对照');await close();
        card=newest();
        await card.getByText(/本地测试材料 · 两段/).waitFor();
        await card.getByRole('textbox',{name:'B · 新增权限',exact:true}).fill('ACCESS_NETWORK_STATE');
        await select('引用A原文');await select('引用B原文');
        await card.getByRole('textbox',{name:'我的观察',exact:true}).fill('新增的声明需要另行确认。');
        await save();await page.reload();await select('继续这份对照');
        assert.equal(await card.getByRole('textbox',{name:'B · 新增权限',exact:true}).inputValue(),'ACCESS_NETWORK_STATE');
        report.android={events:events(android.message),reopened:(await readState(androidUrl)).observation,
            mode:'local test materials and bibliography replay'};
        assert.deepEqual(report.android.events,[]);
        assert.equal((await page.request.get(chat()+'/messages/'+privacy.message.message_id+'/practice')).status(),404);

        await newChat();await send('我想研究海洋遥感叶绿素预测，帮我找找相关方向。');
        await page.getByText('已截止，可作选题参考',{exact:true}).waitFor({timeout:65000});
        const ocean=(await rows()).find(m=>m.direction_discovery?.official_challenges?.status==='updated');
        assert.ok(ocean);
        report.ocean={events:events(ocean),official:ocean.direction_discovery.official_challenges};
        assert.equal(report.ocean.events.filter(x=>x.purpose==='official_challenge_status').length,1);
        const check=()=>execFileSync(python,['-c',
            'import sqlite3,sys;from pathlib import Path;from core.config import ProjectPaths; p=ProjectPaths.from_root(Path(sys.argv[1])).project_db(sys.argv[2]); print(sqlite3.connect(p.resolve().as_uri()+"?mode=ro",uri=True).execute("SELECT value FROM kv_store WHERE key=?",("discovery.official_challenges.last_check",)).fetchone()[0])',
            root,address().get('project')],{encoding:'utf8'}).trim();
        const before=check();
        await newChat();await send('隐私政策分析，每周五小时');
        await page.getByRole('button',{name:'查找相关方向',exact:true}).waitFor();
        await select('查找相关方向');
        const free=await responseFor(null,'隐私政策分析可以怎样观察或评估？');
        report.freeform={events:events(free.message),lastOfficialCheckBefore:before,lastOfficialCheckAfter:check()};
        assertQuery(report.freeform.events,'隐私政策分析');
        assert.equal(report.freeform.lastOfficialCheckAfter,before);
        assert.equal(free.message.direction_discovery.official_challenges.status,'not_covered');

        const foreign=await json(await page.request.post(base+'/api/projects',{data:{topic:'隔离练习验收',domain:'security'}}));
        const foreignProject=foreign.project_id;
        const remote=await json(await page.request.post(base+'/api/projects/'+foreignProject+'/conversations',{data:{title:'其他项目'}}));
        const foreignRoute=base+'/api/projects/'+foreignProject+'/conversations/'+remote.conversation.conversation_id+'/messages/'+privacy.message.message_id+'/practice';
        assert.equal((await page.request.get(foreignRoute)).status(),404);
        await page.goto(savedAddress);await select('继续这份对照');
        assert.match(await newest().getByRole('textbox',{name:'我的观察',exact:true}).inputValue(),/核对地区版本/);
        const applicationAudit=(await json(await page.request.get(project()+'/call-audit?limit=100'))).entries;
        report.modelCalls=applicationAudit.filter(entry=>entry.kind==='model'&&entry.event==='network').length;
        assert.equal(report.modelCalls,0);assert.deepEqual(errors,[]);
        for(const [key,source] of Object.entries(report.originals)){
            assert.match(source.url,/^https:\/\//,key+' did not open');
            assert(source.responses.some(r=>r.status>=200 && r.status<300 &&
                r.type?.includes(key==='reading'?'application/pdf':'text/html')),key+' not delivered');
        }
        assert.match(report.originals.publication.title,/MAPS/);
        report.passed=true;
    }finally{await browser.close();}
}

run().catch(error=>{console.error(error);report.failure=error.message;process.exitCode=1;})
    .finally(()=>{
        report.outbound=audit().filter(record=>!record.blocked_before_network);
        report.blockedBeforeNetwork=audit().filter(record=>record.blocked_before_network);
        fs.writeFileSync(path.join(output,'acceptance.json'),JSON.stringify(report,null,2));server.kill();log.end();
    });
