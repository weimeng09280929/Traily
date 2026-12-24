// Live GETs to the curated official source and public bibliography only.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {spawn}=require('node:child_process');
const {chromium}=require('playwright');

const output=path.resolve(process.argv[2]);
const port=process.env.SRA_CHALLENGE_PORT || '8212';
const base='http://127.0.0.1:'+port;
fs.mkdirSync(output,{recursive:true});
const root=fs.mkdtempSync(path.join(output,'isolated-'));
const server=spawn(path.resolve('venv/Scripts/python.exe'),[
    '-m','tools.serve_local','--mode','demo','--data-root',root,'--port',port,
    '--allow-live-bibliography','--allow-live-challenges',
],{windowsHide:true,stdio:['ignore','pipe','pipe']});
const log=fs.createWriteStream(path.join(output,'server.log'));
server.stdout.pipe(log,{end:false});server.stderr.pipe(log,{end:false});
const evidence={mode:'live',root};

async function verified(response){
    assert.ok(response.ok(),await response.text());
    return response.json();
}

async function run(){
    for(let i=0;i<100;i++){
        if(server.exitCode!==null)throw new Error('Local server exited');
        try{if((await fetch(base+'/api/conversation-capabilities')).ok)break;}catch{}
        if(i===99)throw new Error('Local server unavailable');
        await new Promise(r=>setTimeout(r,250));
    }
    const browser=await chromium.launch({channel:'msedge',headless:true});
    try{
        const page=await browser.newPage({viewport:{width:1440,height:1200}});
        const errors=[];page.on('pageerror',error=>errors.push(error.message));
        const {project_id:pid}=await verified(await page.request.post(base+'/api/projects',{
            data:{topic:'待明确主题的研究',domain:'ai'},
        }));
        await page.goto(base+'/workspace?page=dashboard&project='+pid);
        await page.locator('#ch-project-new').click();
        const send=async text=>{
            assert.doesNotMatch(text,/挑战杯|竞赛|榜题/);
            await page.locator('#ch-input').fill(text);
            await page.locator('[data-ref="send"]').click();
        };
        await send('我想研究海洋遥感叶绿素预测。会一点 Python，没有显卡。');
        await page.getByRole('button',{name:'查找相关方向',exact:true}).waitFor();
        await page.getByText('查找相关团队、论文和官方竞赛榜题',{exact:true}).waitFor();
        await send('帮我找找相关方向');
        const cid=new URL(page.url()).searchParams.get('conversation');
        assert.ok(cid);
        const api=base+'/api/projects/'+pid;
        const chat=api+'/conversations/'+cid;
        const messages=async()=> (await verified(await page.request.get(chat+'/messages?tail=true'))).messages;
        const card=page.locator('.ds-evidence').filter({hasText:'海洋生态环境的遥感大数据智能预报'});
        const challenge=card.locator('.ch-challenge-card');
        await challenge.getByText('海洋生态环境的遥感大数据智能预报',{exact:true}).waitFor({timeout:65000});
        assert.match(await challenge.innerText(),/已截止，可作选题参考/);
        assert.match(await challenge.innerText(),/为什么相关.*卫星遥感/);
        const initial=(await messages()).find(m=>m.direction_discovery?.official_challenges?.by_topic?.['海洋遥感叶绿素预测']);
        evidence.initial=initial.direction_discovery;
        assert.equal(evidence.initial.official_challenges.status,'updated');
        assert.ok(evidence.initial.candidates.length,'No verified paper returned along with the challenge');
        const requestId=initial.request_id;
        evidence.audit=await verified(await page.request.get(api+'/call-audit',{params:{
            operation_id:'chat:'+cid+':'+requestId,limit:100,
        }}));
        assert.ok(evidence.audit.entries.some(e=>e.event==='network'&&e.name==='www.sio.org.cn'&&e.http_status===200));
        assert.ok(!evidence.audit.entries.some(e=>e.event==='network'&&e.kind==='model'));
        await page.screenshot({path:path.join(output,'first-recommendation.png')});
        const open=()=>challenge.getByRole('button',{name:'查看榜题原文',exact:true}).click();
        const detail=page.locator('[data-ref="directionSource"]');
        await open();
        await detail.getByRole('heading',{name:'海洋生态环境的遥感大数据智能预报',exact:true}).waitFor();
        assert.match(await detail.innerText(),/发榜单位：自然资源部第二海洋研究所/);
        assert.match(await detail.innerText(),/报名截止：2024-08-10/);
        const source=detail.getByRole('link',{name:/原发榜通知/});
        assert.match(await source.getAttribute('href'),/^https:\/\/youth\.ecnu\.edu\.cn\//);
        assert.match(await detail.getByRole('link',{name:/官方榜单附件/}).getAttribute('href'),/#page=1$/);
        await page.screenshot({path:path.join(output,'official-source.png')});
        const save=async expected=>{
            const response=page.waitForResponse(r=>r.url().includes('/challenges/')&&r.url().endsWith('/save'));
            await detail.getByRole('button',{name:'保存为项目线索',exact:true}).click();
            assert.equal((await verified(await response)).already_added,expected);
        };
        await save(false);await save(true);
        const {requirements}=await verified(await page.request.get(api+'/discovery/materials'));
        assert.equal(requirements.length,1);
        evidence.saved=requirements[0];
        await page.reload();
        await page.setViewportSize({width:390,height:850});
        await open();
        await detail.getByRole('heading',{name:'海洋生态环境的遥感大数据智能预报',exact:true}).waitFor();
        const refreshed=page.waitForResponse(r=>r.url().includes('/challenges/')&&r.url().endsWith('/refresh'));
        await detail.getByRole('button',{name:'刷新官方状态',exact:true}).click();
        evidence.refreshed=await verified(await refreshed);
        assert.equal(evidence.refreshed.status,'updated');
        await detail.getByText('最新状态：已截止，可作选题参考',{exact:true}).waitFor();
        await page.locator('[data-ref="panelClose"]').click();
        assert.ok(await challenge.getByRole('button',{name:'查看榜题原文',exact:true}).evaluate(el=>document.activeElement===el));
        assert.deepEqual((await messages()).find(m=>m.message_id===initial.message_id).direction_discovery,evidence.initial);
        assert.deepEqual(errors,[]);
        evidence.status='passed';
    }finally{await browser.close();}
}

run().catch(error=>{console.error(error);evidence.failure=error.message;process.exitCode=1;})
    .finally(()=>{
        fs.writeFileSync(path.join(output,'acceptance.json'),JSON.stringify(evidence,null,2));
        server.kill();log.end();
    });
