// Browser acceptance against an isolated demo with real public sources.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {spawn}=require('node:child_process');
const {chromium}=require('playwright');

const destination=path.resolve(process.argv[2]);
const port=process.env.SRA_FIGURE_PORT || '8218';
const base='http://127.0.0.1:'+port;
fs.mkdirSync(destination,{recursive:true});
const root=fs.mkdtempSync(path.join(destination,'isolated-'));
const server=spawn(path.resolve('venv/Scripts/python.exe'),[
    '-m','tools.serve_local','--mode','demo','--data-root',root,'--port',port,
    '--allow-live-bibliography','--allow-live-challenges',
],{windowsHide:true,stdio:['ignore','pipe','pipe']});
const log=fs.createWriteStream(path.join(destination,'server.log'));
server.stdout.pipe(log,{end:false});server.stderr.pipe(log,{end:false});
const evidence={mode:'live browser and bibliography; image failure injected; figure replies from verified captions',root};

async function json(response){
    assert.ok(response.ok(),await response.text());
    return response.json();
}

async function run(){
    for(let i=0;i<100;i++){
        if(server.exitCode!==null)throw new Error('Local server exited');
        try{if((await fetch(base+'/api/conversation-capabilities')).ok)break;}catch{}
        if(i===99)throw new Error('Local server unavailable');
        await new Promise(resolve=>setTimeout(resolve,250));
    }
    const browser=await chromium.launch({channel:'msedge',headless:true});
    try{
        const context=await browser.newContext({viewport:{width:1440,height:1180}});
        const page=await context.newPage();
        const external=[],errors=[];
        page.on('request',r=>{if(/^https?:/.test(r.url())&&!r.url().startsWith(base+'/'))external.push(r.url());});
        page.on('pageerror',e=>errors.push(e.message));
        const send=async text=>{
            await page.locator('#ch-input').fill(text);
            await page.locator('[data-ref="send"]').click();
        };
        const url=()=>new URL(page.url()).searchParams;
        const project=()=>base+'/api/projects/'+url().get('project');
        const messages=async()=> (await json(await page.request.get(project()+'/conversations/'+url().get('conversation')+'/messages?tail=true'))).messages;
        const audit=async()=> (await json(await page.request.get(project()+'/call-audit?limit=100'))).entries
            .filter(item=>item.event==='network');
        const shot=name=>page.screenshot({path:path.join(destination,name+'.png')});
        const intro=page.locator('[data-ref="onboarding"]');
        const candidates=page.locator('.ch-message-assistant .ds-evidence').filter({
            has:page.getByRole('button',{name:'接着看这篇',exact:true}),
        });
        const detail=page.locator('[data-ref="directionSource"]');
        const close=()=>page.locator('[data-ref="panelClose"]').click();
        await page.goto(base+'/');
        await intro.getByText(/说说你的专业/).waitFor();
        await shot('new-user');
        await intro.getByRole('button',{name:'我只有专业，还没想好方向',exact:true}).click();
        await intro.getByText('你学的是什么专业？',{exact:true}).waitFor();
        assert.equal(external.length,0);
        await send('信息安全，大二，还没想好');
        await page.getByRole('button',{name:'查看全部 12 个方向',exact:true}).waitFor();
        await page.getByRole('button',{name:'人因安全与反欺诈',exact:true}).click();
        await page.getByRole('button',{name:'密码强度提示能告诉用户下一步该怎么改吗？',exact:true}).waitFor();
        assert.equal(await intro.isVisible(),false);
        assert.deepEqual(await audit(),[]);
        evidence.professional={startExternal:0,sourceCallsBeforeSearch:0,options:2};
        await page.getByRole('button',{name:'哪些网址特征能帮助识别钓鱼网站？',exact:true}).click();
        await page.getByRole('button',{name:'查这个问题的论文、团队和榜题',exact:true}).click();
        await candidates.first().waitFor({timeout:55000});
        await page.locator('.ch-challenge-status').waitFor({timeout:15000});
        evidence.professional.network=await audit();

        await page.locator('#ch-project-new').click();
        await intro.getByRole('button',{name:'我已经有一点兴趣',exact:true}).click();
        await intro.getByText(/你对什么有点好奇/).waitFor();
        await send('我想知道，卫星能不能看出海水里的叶绿素变化。');
        await page.getByRole('button',{name:'查找相关方向',exact:true}).waitFor();
        assert.deepEqual(await audit(),evidence.professional.network);
        await send('帮我找找相关方向');
        const ocean=candidates.filter({hasText:'Forecasting Ocean Chlorophyll in the Equatorial Pacific'});
        const figureOpen=ocean.getByRole('button',{name:'带我看懂这张图',exact:true});
        await figureOpen.waitFor({timeout:60000});
        await ocean.getByText('已截止，可作选题参考',{exact:true}).waitFor({timeout:30000});
        const found=(await messages()).find(m=>m.direction_discovery?.candidates?.some(c=>c.figure));
        assert.equal(found.direction_discovery.official_challenges.status,'updated');
        const figure=found.direction_discovery.candidates.find(c=>c.figure).figure;
        evidence.ocean=found.direction_discovery;
        assert.ok((await messages()).filter(m=>m.role==='user').every(m=>!/挑战杯|比赛|榜题/.test(m.content)));
        await page.setViewportSize({width:1440,height:1330});
        await ocean.evaluate(card=>{
            const log=card.closest('.ch-messages');
            log.scrollTop+=card.closest('article').getBoundingClientRect().top-log.getBoundingClientRect().top-4;
        });
        await shot('first-recommendation');
        await page.setViewportSize({width:1440,height:1180});
        const beforeFigure=await audit();
        await figureOpen.click();
        await detail.getByRole('heading',{name:/图 4/}).waitFor();
        const image=detail.locator('.ch-figure-image');
        await page.waitForFunction(()=>document.querySelector('[data-ref="directionSource"] img')?.naturalWidth===1535);
        assert.equal(await detail.getByRole('link',{name:'出版方图号与图注',exact:true}).getAttribute('href'),figure.source_url);
        assert.match(await detail.innerText(),/CC BY 4.0/);
        await ocean.getByText('图 4 · 看图小任务',{exact:true}).waitFor();
        await send('灰线又代表什么？');
        await page.getByText(/灰线表示各次单独的预报/).waitFor();
        const answer=(await messages()).find(m=>m.direction_discovery?.figure_reading?.figure);
        assert.deepEqual(answer.direction_discovery.figure_reading.figure,figure);
        await shot('figure-and-followup');
        await page.reload();
        await figureOpen.click();
        await detail.getByRole('heading',{name:/图 4/}).waitFor();
        assert.equal(await image.getAttribute('src'),figure.asset_url);
        assert.deepEqual(await audit(),beforeFigure);
        evidence.reading={answer:answer.content,network:0,figure};

        await close();
        await page.setViewportSize({width:390,height:850});
        const draft='我还想比较蓝线与黑线';
        await page.locator('#ch-input').fill(draft);
        await figureOpen.click();
        await detail.getByRole('button',{name:'放大原图',exact:true}).click();
        assert.ok(await detail.locator('.ch-figure-enlarged').evaluate(el=>el.scrollWidth>el.clientWidth));
        await close();
        assert.equal(await page.locator('#ch-input').inputValue(),draft);
        assert.ok(await figureOpen.evaluate(el=>el===document.activeElement));
        await page.route('**'+figure.asset_url,route=>route.abort('failed'));
        await page.reload();
        await figureOpen.click();
        await detail.getByText(/图片加载失败/).waitFor();
        await detail.getByText(figure.caption,{exact:true}).waitFor();
        await detail.getByRole('link',{name:'打开出版方原图',exact:true}).waitFor();
        await close();
        await page.unroute('**'+figure.asset_url);
        assert.deepEqual(await audit(),beforeFigure);
        evidence.mobile={zoom:true,restoredFocus:true,preservedDraft:true,failedImageFallback:true};

        await page.setViewportSize({width:1440,height:1180});
        await send('我想研究密码强度评分与提示。帮我找找相关方向。');
        const other=candidates.filter({hasText:'密码强度提示能告诉用户哪里需要改吗'}).last();
        await other.getByRole('button',{name:'接着看这篇',exact:true}).click({timeout:60000});
        await detail.getByText(/暂未收录可展示的论文图/).waitFor();
        assert.equal(await other.getByRole('button',{name:'带我看懂这张图',exact:true}).count(),0);
        await other.locator('xpath=..').locator('.ch-challenge-status').waitFor({timeout:20000});
        const beforeOtherQuestion=await audit();
        await send('灰线又代表什么？');
        await page.getByText(/这次讨论没有选中可核验的论文图/).waitFor();
        const switched=(await messages()).filter(m=>m.direction_discovery?.figure_reading).at(-1);
        assert.equal(switched.direction_discovery.figure_reading.figure,null);
        assert.doesNotMatch(switched.content,/各次单独的预报/);
        evidence.other={work:switched.direction_discovery.figure_reading.work,answer:switched.content};
        evidence.network=await audit();
        assert.deepEqual(evidence.network.map(item=>item.id),beforeOtherQuestion.map(item=>item.id));
        assert.ok(!evidence.network.some(item=>item.kind==='model'));
        assert.deepEqual(external,[]);
        assert.deepEqual(errors,[]);
        evidence.status='passed';
    }finally{await browser.close();}
}

run().catch(error=>{console.error(error);evidence.failure=error.message;process.exitCode=1;})
    .finally(()=>{
        fs.writeFileSync(path.join(destination,'acceptance.json'),JSON.stringify(evidence,null,2));
        server.kill();log.end();
    });
