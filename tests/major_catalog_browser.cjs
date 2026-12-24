// Browser acceptance with isolated application state and pass-through query tracing.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {chromium} = require('playwright');

const directory = path.resolve(process.argv[2]);
const port = process.env.SRA_CATALOG_PORT || '8224';
const base = 'http://127.0.0.1:' + port;
fs.mkdirSync(directory, {recursive:true});
const root = fs.mkdtempSync(path.join(directory, 'isolated-'));
const trace = path.join(root, 'outbound.jsonl');
const report = {mode:'live browser and public sources', root};
const backend = `
import json
import sys
from pathlib import Path
from tools.serve_local import configure, disable_live_calls

root, port = Path(sys.argv[1]), int(sys.argv[2])
configure('demo', port, root, False)
disable_live_calls(allow_bibliography=True, allow_challenges=True)
from core.tools import openalex_search, crossref_search
from core.workspace import official_challenges
from web.api import app
import uvicorn

def traced(module, key):
    original = module.http_get
    def get(url, **kwargs):
        params = kwargs.get('params') or {}
        with (root / 'outbound.jsonl').open('a', encoding='utf-8') as handle:
            handle.write(json.dumps({'url':url, 'query':params.get(key)}, ensure_ascii=False) + '\\n')
        return original(url, **kwargs)
    module.http_get = get

traced(openalex_search, 'search')
traced(crossref_search, 'query.bibliographic')
traced(official_challenges, None)
uvicorn.run(app, host='127.0.0.1', port=port, log_level='warning')
`;
const server = spawn(path.resolve('venv/Scripts/python.exe'), ['-c', backend, root, port], {
    windowsHide:true, stdio:['ignore','pipe','pipe'],
});
const log = fs.createWriteStream(path.join(directory, 'server.log'));
server.stdout.pipe(log,{end:false});server.stderr.pipe(log,{end:false});
const records = () => fs.existsSync(trace) ? fs.readFileSync(trace,'utf8').trim().split('\n').map(line=>JSON.parse(line)) : [];

async function json(response){
    assert.ok(response.ok(), await response.text());
    return response.json();
}

async function run(){
    for(let i=0;i<100;i++){
        if(server.exitCode!==null)throw Error('Isolated server exited');
        try{if((await fetch(base+'/api/conversation-capabilities')).ok)break;}catch{}
        if(i===99)throw Error('Isolated server unavailable');
        await new Promise(resolve=>setTimeout(resolve,250));
    }
    const browser=await chromium.launch({channel:'msedge',headless:true});
    try{
        const context=await browser.newContext({viewport:{width:1440,height:1300}});
        const page=await context.newPage();
        const errors=[];page.on('pageerror',error=>errors.push(error.message));
        const send=async text=>{
            await page.locator('#ch-input').fill(text);
            await page.locator('[data-ref="send"]').click();
        };
        const params=()=>new URL(page.url()).searchParams;
        const project=()=>base+'/api/projects/'+params().get('project');
        const messages=async()=> (await json(await page.request.get(project()+'/conversations/'+params().get('conversation')+'/messages?tail=true'))).messages;
        const snapshot=async id=>(await messages()).find(m=>m.direction_discovery?.selected_question?.id===id);
        const shot=name=>page.screenshot({path:path.join(directory,name+'.png')});
        const catalog=page.locator('.ch-major-catalog').last();
        const direction=(id)=>catalog.locator('[data-catalog-control="'+id+'"]');
        const choose=async (group,id)=>{
            await direction(group).click();
            await direction(id).click();
        };
        const start=()=>catalog.getByRole('button',{name:'查这个问题的论文、团队和榜题',exact:true}).click();
        const detail=page.locator('[data-ref="directionSource"]');
        const close=()=>page.locator('[data-ref="panelClose"]').click();
        const result=title=>page.locator('.ch-message-assistant').filter({
            has:page.locator('.ch-question-result').getByRole('heading',{name:title,exact:true}),
        });
        const current=async (id,title)=>{
            const article=result(title);
            await article.locator('.ch-challenge-status').waitFor({timeout:60000});
            const message=await snapshot(id);
            assert.ok(message);
            return {article,message,work:message.direction_discovery.candidates[0]?.work};
        };
        const position=locator=>locator.evaluate(element=>{
            const log=element.closest('.ch-messages');
            log.scrollTop+=element.getBoundingClientRect().top-log.getBoundingClientRect().top-5;
        });
        async function inspectLink(link){
            const popup=page.waitForEvent('popup');
            await link.click();
            const external=await popup;
            try{
                await external.waitForLoadState('domcontentloaded',{timeout:14000});
                return {url:external.url(),title:await external.title()};
            }catch(error){
                return {url:external.url(),error:error.message};
            }finally{await external.close();}
        }
        const privacyTitle='App 的隐私政策有没有讲清数据用途？';
        const androidTitle='同一个开源应用更新前后，申请的权限有什么变化？';
        const oceanTitle='卫星观测能帮我们预测海洋叶绿素变化吗？';
        const privacyQuery='mobile app privacy policy data practices disclosure analysis';
        const androidQuery='Android app permission requests evolution releases longitudinal';

        await page.goto(base+'/');
        await page.getByRole('button',{name:'我只有专业，还没想好方向',exact:true}).click();
        await send('我是信息安全专业，大二，还没想好做什么。');
        await catalog.getByRole('heading',{name:'信息安全研究方向'}).waitFor();
        assert.equal(await catalog.locator('.ch-major-direction').count(),4);
        assert.deepEqual(records(),[]);
        await catalog.getByRole('button',{name:'查看全部 12 个方向',exact:true}).click();
        assert.equal(await catalog.locator('.ch-major-direction').count(),12);
        const directoryMessage=(await messages()).find(m=>m.direction_discovery?.catalog);
        assert.ok(directoryMessage);
        for(const group of directoryMessage.direction_discovery.catalog.directions){
            await direction(group.id).click();
            assert.ok(await catalog.locator('.ch-major-question').count()>=2);
            await direction(group.id).click();
        }
        assert.deepEqual(records(),[]);
        report.browsing={external:0,count:12,questions:directoryMessage.direction_discovery.catalog.directions.flatMap(d=>d.questions).length};
        await position(catalog);await shot('major-overview');
        await choose('data','app-policy-purpose');
        assert.match(await catalog.locator('.ch-question-selection').innerText(),/收集什么、用于什么、是否共享/);
        await position(catalog.locator('.ch-major-expanded'));await shot('major-questions');
        assert.deepEqual(records(),[]);
        // Delay the normal message request while the student changes the local selection.
        let releasePrivacy, caughtPrivacy;
        const pause=new Promise(resolve=>{releasePrivacy=resolve;});
        const caught=new Promise(resolve=>{caughtPrivacy=resolve;});
        const holdPrivacy=async route=>{
            const req=route.request();
            if(req.method()==='POST' && req.postDataJSON()?.catalog_selection?.question_id==='app-policy-purpose'){
                caughtPrivacy();
                await pause;
            }
            await route.continue();
        };
        await page.route('**/conversations/*/messages',holdPrivacy);
        await start();
        try{
            await Promise.race([caught,new Promise((_,reject)=>{
                const timer=setTimeout(()=>reject(Error('Privacy search request did not start')),8000);
                timer.unref();
            })]);
            await choose('software','android-permission-evolution');
            assert.match(await catalog.locator('.ch-question-selection').innerText(),/权限清单/);
            assert.deepEqual(records(),[]);
        }finally{releasePrivacy();}
        const privacy=await current('app-policy-purpose',privacyTitle);
        await page.unroute('**/conversations/*/messages',holdPrivacy);
        assert.match(await catalog.locator('.ch-question-selection').innerText(),/权限清单/);
        report.delayedSelection=true;
        assert.ok(privacy.work,'No qualified real privacy work was returned');
        assert.deepEqual([...new Set(records().map(x=>x.query))],[privacyQuery]);
        assert.equal(await privacy.article.locator('.ds-title').count(),privacy.message.direction_discovery.candidates.length);
        assert.match(await privacy.article.innerText(),/为什么相关/);
        assert.match(await privacy.article.innerText(),/暂无直接匹配/);
        await position(privacy.article);
        await privacy.article.getByRole('button',{name:'查看团队作品依据',exact:true}).click();
        await detail.getByRole('heading',{name:'Usable Privacy Policy Project',exact:true}).waitFor();
        await shot('privacy-result');
        report.team=await inspectLink(detail.getByRole('link',{name:'打开团队项目页和关联证据',exact:true}));
        await close();
        await privacy.article.getByRole('button',{name:'看谁还在做',exact:true}).click();
        await detail.getByRole('heading',{name:privacy.work.title,exact:true}).waitFor();
        assert.match(await detail.innerText(),/作者身份依据/);
        assert.ok((await detail.innerText()).includes(privacy.work.venue));
        report.privacy={work:privacy.work,reason:privacy.message.direction_discovery.candidates[0].reason,
            query:privacyQuery,original:await inspectLink(detail.getByRole('link',{name:'打开原始论文出处',exact:true}))};
        const saved=async()=>{
            const reply=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/save'));
            await detail.getByRole('button',{name:'加入文献库',exact:true}).click();
            return json(await reply);
        };
        const first=await saved(), duplicate=await saved();
        assert.equal(first.already_added,false);assert.equal(duplicate.already_added,true);
        assert.equal(first.paper_id,duplicate.paper_id);
        report.paperDedup=duplicate.paper_id;
        await close();
        const before=records().length;
        await catalog.locator('.ch-question-selection').getByRole('heading',{name:androidTitle,exact:true}).waitFor();
        assert.match(await catalog.locator('.ch-question-selection').innerText(),/权限清单/);
        assert.equal(records().length,before);
        await start();
        const android=await current('android-permission-evolution',androidTitle);
        assert.ok(android.work,'No qualified real Android work was returned');
        assert.deepEqual([...new Set(records().slice(before).map(x=>x.query))],[androidQuery]);
        report.android={work:android.work,query:androidQuery,reason:android.message.direction_discovery.candidates[0].reason};
        await page.reload();
        await privacy.article.getByRole('button',{name:'看谁还在做',exact:true}).click();
        await detail.getByRole('heading',{name:privacy.work.title,exact:true}).waitFor();
        await close();
        await send('这篇论文为什么相关？');
        await page.getByText('当前打开的是《'+privacy.work.title+'》。',{exact:false}).waitFor();
        report.reopenedPaperDiscussion=true;
        await page.setViewportSize({width:390,height:850});
        await catalog.getByRole('button',{name:'收起其余方向',exact:true}).click();
        await catalog.getByRole('button',{name:'查看全部 12 个方向',exact:true}).click();
        await direction('hardware').click();
        await direction('verified-boot').click();
        assert.match(await catalog.locator('.ch-question-selection').innerText(),/固件/);
        const androidButton=android.article.getByRole('button',{name:'看谁还在做',exact:true});
        await androidButton.click();
        await detail.getByRole('heading',{name:android.work.title,exact:true}).waitFor();
        await close();
        assert.ok(await androidButton.evaluate(el=>el===document.activeElement));
        report.mobile={fullCatalog:true,selection:true,focusRestored:true};
        await page.setViewportSize({width:1440,height:1300});

        const sameProject=()=>page.locator('#ch-project-new').click();
        await sameProject();
        const startEnvironment=records().length;
        await send('我是环境科学专业，还没想好');
        await catalog.getByRole('heading',{name:'环境科学研究方向'}).waitFor();
        assert.equal(await catalog.locator('.ch-major-direction').count(),3);
        await choose('water','ocean-chlorophyll');
        assert.equal(records().length,startEnvironment);
        await start();
        const ocean=await current('ocean-chlorophyll',oceanTitle);
        assert.equal(ocean.message.direction_discovery.official_challenges.status,'updated');
        await ocean.article.getByRole('button',{name:'带我看懂这张图',exact:true}).waitFor();
        assert.match(await ocean.article.innerText(),/已截止，可作选题参考/);
        await ocean.article.getByRole('button',{name:'查看榜题原文',exact:true}).click();
        const attachment=detail.getByRole('link',{name:/官方榜单附件/});
        const href=await attachment.getAttribute('href');
        assert.match(href,/#page=1$/);
        for(const expected of [false,true]){
            const saveChallenge=page.waitForResponse(r=>r.url().includes('/challenges/')&&r.url().endsWith('/save'));
            await detail.getByRole('button',{name:'保存为项目线索',exact:true}).click();
            assert.equal((await json(await saveChallenge)).already_added,expected);
        }
        report.environment={title:ocean.work.title,attachment:href,queries:records().slice(startEnvironment)};
        await shot('environment-official-source');
        await close();
        await page.reload();
        await ocean.article.getByRole('button',{name:'查看榜题原文',exact:true}).click();
        assert.equal(await attachment.getAttribute('href'),href);
        await close();
        report.environment.reopenedAndDeduplicated=true;

        await sameProject();
        await send('我是天文学专业，还没想好。');
        await page.getByText(/最近最感兴趣的是哪门课/).waitFor();
        await send('我想研究城市热岛。');
        await page.getByRole('button',{name:'查找相关方向',exact:true}).waitFor();
        await sameProject();
        const beforeFree=records().length;
        await send('我是信息安全专业，但想研究隐私政策分析，每周只有五小时。');
        await page.getByText(/按每周五小时安排/).waitFor();
        assert.equal(await catalog.count(),0);
        assert.equal(records().length,beforeFree);
        await send('帮我查隐私政策分析的论文和相关方向。');
        await page.locator('.ch-challenge-status').last().waitFor({timeout:60000});
        const free=records().slice(beforeFree);
        assert.deepEqual([...new Set(free.map(x=>x.query).filter(Boolean))],['隐私政策分析']);
        assert.ok(free.every(x=>x.query));
        report.freeform={queries:free,personalConditionsKeptLocal:true,unknownMajorAccepted:true};
        const audit=(await json(await page.request.get(project()+'/call-audit?limit=100'))).entries;
        report.network=records();
        report.modelCalls=audit.filter(item=>item.event==='network'&&item.kind==='model').length;
        assert.equal(report.modelCalls,0);assert.deepEqual(errors,[]);
        report.status='passed';
    }finally{await browser.close();}
}

run().catch(error=>{console.error(error);report.failure=error.message;process.exitCode=1;})
    .finally(()=>{
        report.network=records();
        fs.writeFileSync(path.join(directory,'acceptance.json'),JSON.stringify(report,null,2));
        server.kill();log.end();
    });
