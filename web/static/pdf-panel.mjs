import {getDocument, GlobalWorkerOptions} from "./vendor/pdfjs/pdf.min.mjs";

GlobalWorkerOptions.workerSrc = new URL("./vendor/pdfjs/pdf.worker.min.mjs", import.meta.url).href;

export async function openPdf(host, bytes, initialPage, onPage, signal) {
    const task = getDocument({data: bytes, isEvalSupported: false});
    signal.addEventListener("abort", () => { task.destroy().catch(() => {}); }, {once: true});
    const pdf = await task.promise;
    if (signal.aborted) return;
    const element = (tag, label = "") => Object.assign(document.createElement(tag), {textContent: label});
    const toolbar = element("div");
    toolbar.className = "ch-pdf-toolbar";
    const viewport = element("div");
    viewport.className = "ch-pdf-pages";
    viewport.tabIndex = 0;
    viewport.setAttribute("aria-label", "PDF 页面");
    const pageInput = element("input");
    Object.assign(pageInput, {type:"number", min:1, max:pdf.numPages});
    pageInput.setAttribute("aria-label","PDF 页码");
    const button = (label, action) => {
        const node = element("button", label);
        node.type = "button";
        node.className = "ch-text-button";
        node.onclick = action;
        return node;
    };
    const status = element("span");
    status.setAttribute("role","status");
    const previous = button("上一页", () => go(current-1));
    const next = button("下一页", () => go(current+1));
    toolbar.append(previous, pageInput, element("span", "/ "+pdf.numPages),
        button("跳转", () => go(Number(pageInput.value))), next,
        button("缩小", () => resize(Math.max(0.65, zoom-0.25))),
        button("放大", () => resize(Math.min(2, zoom+0.25))),
        button("适应宽度", () => resize(1)), status);
    host.replaceChildren(toolbar, viewport);
    const first = await pdf.getPage(1);
    const size = first.getViewport({scale:1});
    let current = 1, zoom = 1, raf = 0, generation = 0, target = 0;
    const slots = Array.from({length:pdf.numPages}, (_, i) => {
        const node = element("div");
        node.className = "ch-pdf-page";
        node.dataset.page = String(i+1);
        node.style.aspectRatio = size.width+"/"+size.height;
        node.setAttribute("aria-label","PDF 第 "+(i+1)+" 页");
        viewport.append(node);
        return node;
    });
    const rendering = new Map();
    function setCurrent(page) {
        current = page;
        pageInput.value = page;
        previous.disabled = page === 1;
        next.disabled = page === pdf.numPages;
        onPage(page);
    }
    async function render(pageNumber) {
        const node = slots[pageNumber-1];
        if (!node || node.dataset.rendered || rendering.has(pageNumber) || signal.aborted) return;
        const epoch = generation;
        const entry = {};
        rendering.set(pageNumber, entry);
        try {
            const page = await pdf.getPage(pageNumber);
            if (epoch !== generation || signal.aborted || Math.abs(current-pageNumber)>2) return;
            const original = page.getViewport({scale:1});
            const scale = node.clientWidth / original.width;
            const output = page.getViewport({scale:scale*Math.min(devicePixelRatio || 1, 2)});
            const canvas = element("canvas");
            canvas.width = Math.ceil(output.width);
            canvas.height = Math.ceil(output.height);
            node.style.aspectRatio = original.width+"/"+original.height;
            entry.task = page.render({canvasContext:canvas.getContext("2d"),viewport:output});
            await entry.task.promise;
            if (epoch === generation && !signal.aborted && Math.abs(current-pageNumber)<=2) {
                node.replaceChildren(canvas);
                node.dataset.rendered = "true";
            }
        } catch(e) {
            if (!signal.aborted && e.name !== "RenderingCancelledException") status.textContent = "第 "+pageNumber+" 页无法渲染";
        } finally {
            if(rendering.get(pageNumber)===entry) rendering.delete(pageNumber);
        }
    }
    function renderNearby() {
        for (let i=0; i<slots.length; i++) {
            if (Math.abs(i+1-current)<=2) render(i+1);
            else if (slots[i].dataset.rendered) {
                slots[i].replaceChildren();
                delete slots[i].dataset.rendered;
            }
        }
    }
    function go(number) {
        const page = Math.max(1,Math.min(pdf.numPages,Math.trunc(number)||1));
        setCurrent(page);
        target = page;
        viewport.scrollTop = slots[page-1].offsetTop-slots[0].offsetTop;
        requestAnimationFrame(() => { if (target===page) target=0; });
        renderNearby();
    }
    function resize(value) {
        zoom=value;
        generation++;
        for (const entry of rendering.values()) entry.task?.cancel();
        rendering.clear();
        const width=Math.max(140,viewport.clientWidth-22)*zoom;
        for(const slot of slots){
            slot.style.width=width+"px";
            delete slot.dataset.rendered;
        }
        go(current);
    }
    pageInput.onkeydown = event => { if(event.key==="Enter"){event.preventDefault();go(Number(pageInput.value));} };
    viewport.addEventListener("scroll", () => {
        cancelAnimationFrame(raf);
        raf=requestAnimationFrame(() => {
            if(target || signal.aborted) return;
            const top=viewport.scrollTop+Math.min(70,viewport.clientHeight/4)+slots[0].offsetTop;
            const atBottom=viewport.scrollTop+viewport.clientHeight>=viewport.scrollHeight-2;
            let page=atBottom ? pdf.numPages : slots.findIndex(slot=>slot.offsetTop+slot.offsetHeight>top)+1;
            if(!page)page=pdf.numPages;
            if(page!==current){setCurrent(page);renderNearby();}
        });
    });
    const observer = new ResizeObserver(() => {
        if(viewport.clientWidth && viewport.clientWidth!==lastWidth){
            lastWidth=viewport.clientWidth;
            resize(zoom);
        }
    });
    let lastWidth=viewport.clientWidth;
    observer.observe(viewport);
    signal.addEventListener("abort",()=>{observer.disconnect();cancelAnimationFrame(raf);},{once:true});
    current=Math.max(1,Math.min(pdf.numPages,initialPage||1));
    resize(1);
    return {go};
}
