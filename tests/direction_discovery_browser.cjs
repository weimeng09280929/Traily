// Real FastAPI, isolated SQLite, ordinary workspace UI. Run with playwright and Edge.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {chromium} = require('playwright');

const evidence = path.resolve(process.argv[2]);
const port = Number(process.env.SRA_DIRECTION_PORT || 8198);
const base = `http://127.0.0.1:${port}`;
const python = process.env.SRA_BROWSER_PYTHON || path.resolve('venv/Scripts/python.exe');
const sample = '我是信息安全方向的大二学生，会一点 Python，没有显卡，想在两个月内做出初步结果。帮我找找有哪些值得了解的方向，最好有真实团队和论文可以参考。';
fs.mkdirSync(evidence, {recursive:true});
const dataRoot = fs.mkdtempSync(path.join(evidence,'live-data-'));
const serverArgs = ['-m','tools.serve_local','--mode','demo','--allow-live-bibliography','--data-root',dataRoot,'--port',String(port)];
const server = spawn(python, serverArgs, {windowsHide:true, stdio:['ignore','pipe','pipe']});
const log = fs.createWriteStream(path.join(evidence,'live-server.log'));
server.stdout.pipe(log, {end:false});server.stderr.pipe(log, {end:false});

async function json(response) {
    assert.ok(response.ok(), `${response.url()} -> ${response.status()} ${await response.text()}`);
    return response.json();
}

async function run() {
    for (let i=0; i<100; i++) {
        if (server.exitCode !== null) throw new Error('Isolated server exited. Check the server log.');
        try { if ((await fetch(base+'/api/conversation-capabilities')).ok) break; } catch {}
        if (i===99) throw new Error('Isolated server did not start.');
        await new Promise(resolve=>setTimeout(resolve,350));
    }
    const browser = await chromium.launch({channel:'msedge',headless:true});
    const errors = [];
    const report = {mode:'live', dataRoot};
    try {
        const context = await browser.newContext({viewport:{width:1440,height:1080}});
        const page = await context.newPage();
        page.on('pageerror', error=>errors.push(error.message));
        const created = await json(await page.request.post(base+'/api/projects',{
            data:{topic:'待明确主题的研究',domain:'ai'},
        }));
        const pid = created.project_id;
        await page.goto(base+'/workspace?page=dashboard&project='+pid);
        await page.locator('#ch-project-new').click();
        const send = async text=>{
            await page.locator('#ch-input').fill(text);
            await page.locator('[data-ref="send"]').click();
        };
        await send(sample);
        const first = page.locator('.ch-message-assistant').first();
        await first.waitFor({timeout:65000});
        const cid = new URL(page.url()).searchParams.get('conversation');
        assert.ok(cid);
        const endpoint = base+`/api/projects/${pid}/conversations/${cid}`;
        const messages = async()=> (await json(await page.request.get(endpoint+'/messages?tail=true'))).messages;
        const audit = async requestId=>json(await page.request.get(base+`/api/projects/${pid}/call-audit`,{
            params:{operation_id:`chat:${cid}:${requestId}`,limit:100},
        }));
        let history = await messages();
        assert.deepEqual(history.filter(m=>m.role==='user').map(m=>m.content),[sample]);
        const discovery = history.find(m=>m.direction_discovery);
        assert.ok(discovery, JSON.stringify(history));
        report.discovery = discovery.direction_discovery;
        report.discoveryAudit = await audit(discovery.request_id);
        if (!report.discovery.candidates.length) {
            await page.screenshot({path:path.join(evidence,'live-no-results.png')});
            throw new Error(JSON.stringify(report.discovery));
        }
        const candidate = report.discovery.candidates[0], initial = first.locator('.ch-direction-card').first();
        const detail = page.locator('[data-ref="directionSource"]');
        const open = async()=>{
            await initial.getByRole('button',{name:'看谁还在做',exact:true}).click();
            await detail.getByRole('heading',{name:candidate.work.title,exact:true}).waitFor();
            assert.ok((await detail.innerText()).includes(candidate.author.name));
            assert.ok((await detail.innerText()).includes(candidate.work.venue));
            assert.equal(await detail.getByRole('link',{name:'打开原始论文出处'}).getAttribute('href'),candidate.work.source_url);
        };
        await open();
        await page.locator('.ch-messages').evaluate(node=>{node.scrollTop=0;});
        await page.screenshot({path:path.join(evidence,'live-source.png')});
        const seeds = JSON.parse(fs.readFileSync('content/discovery/security.json','utf8'));
        assert.ok(!JSON.stringify(seeds).toLowerCase().includes(candidate.author.name.toLowerCase()));
        const newPage = context.waitForEvent('page');
        await detail.getByRole('link',{name:'打开原始论文出处'}).click();
        const original = await newPage;
        try {
            await original.waitForLoadState('domcontentloaded',{timeout:20000});
            await original.waitForFunction(() => document.title && !/^redirecting/i.test(document.title),
                undefined,{timeout:10000});
            report.original = {url:original.url(), title:await original.title()};
        } catch(error) {
            report.original = {url:original.url(),title:await original.title().catch(()=>''),error:error.message};
        }
        await original.close();
        const add = detail.getByRole('button',{name:'加入文献库',exact:true});
        const saved = async()=>{
            const response = page.waitForResponse(r=>r.request().method()==='POST' && r.url().endsWith('/save'));
            await add.click();
            return json(await response);
        };
        const firstSave = await saved();
        const secondSave = await saved();
        assert.equal(firstSave.already_added,false);
        assert.equal(secondSave.already_added,true);
        assert.equal(secondSave.paper_id,firstSave.paper_id);
        const workspace = await json(await page.request.get(base+`/api/projects/${pid}/workspace?include_chat=false`));
        assert.equal(workspace.papers.length,1);
        assert.equal(workspace.papers[0].title,candidate.work.title);
        assert.equal(workspace.papers[0].has_uploaded_pdf,false);
        report.saved = {firstSave, secondSave, count:workspace.papers.length, hasPdf:workspace.papers[0].has_uploaded_pdf};
        await page.reload();
        await open();
        await page.locator('[data-ref="panelClose"]').click();
        await send('继续讲刚才那个方向');
        await page.locator('.ch-message-assistant').nth(1).waitFor();
        history = await messages();
        const continued = history.find(m=>m.direction_discovery?.status==='follow');
        assert.ok(continued, JSON.stringify(history));
        assert.deepEqual(continued.direction_discovery.candidates,[candidate]);
        assert.ok(continued.content.includes(candidate.author.name) && continued.content.includes(candidate.work.title));
        report.followAudit = await audit(continued.request_id);
        await page.screenshot({path:path.join(evidence,'live-follow.png')});
        assert.deepEqual(errors,[]);
        report.status = 'passed';
    } finally {
        report.browserErrors = errors;
        fs.writeFileSync(path.join(evidence,'live.json'),JSON.stringify(report,null,2));
        await browser.close();
    }
}

run().catch(error=>{console.error(error);process.exitCode=1;}).finally(()=>{
    server.kill();
    log.end();
});
