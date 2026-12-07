const test=require("node:test");
const A=require("node:assert/strict");
const path=require("node:path");
const {readFileSync}=require("node:fs");
const crypto=require("node:crypto");
const {JSDOM,VirtualConsole}=require("jsdom");
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
const waitFor=async p=>{for(let i=0;i<100;i++){if(p())return;await sleep(25);}throw Error("Timed out waiting for UI");};
test("interactive private preview: video, image, gallery, transform and timeline",async ()=>{
  const html=readFileSync(process.env.PROGEN_PREVIEW_FILE,"utf8");
  A.match(html,/connect-src 'none'/);
  const errors=[],copied=[];
  const vc=new VirtualConsole();
  vc.on("jsdomError",e=>{if(!String(e).match(/HTMLMediaElement/))errors.push(e.message);});
  let network=0;
  const dom=new JSDOM(html,{url:"https://preview.example/creative",runScripts:"dangerously",pretendToBeVisual:true,virtualConsole:vc,
    beforeParse(w){
      Object.defineProperty(w.crypto,"randomUUID",{value:crypto.randomUUID});
      w.fetch=async()=>{network++;throw Error("No network allowed")};
      Object.defineProperty(w.navigator,"clipboard",{value:{writeText:async t=>copied.push(t)}});
    }});
  try{
    const d=dom.window.document,$=id=>d.getElementById(id);
    const type=(id,v)=>{$(id).value=v;$(id).dispatchEvent(new dom.window.Event("input",{bubbles:true}));};
    const button=()=>d.querySelector("[data-generate]");
    A.equal($("mode-heading").textContent,"Video");
    A.equal($("timeline").hidden,false);
    A.equal(d.querySelectorAll("#gallery-grid .card").length,4);
    d.querySelector("#gallery-grid .card-visual").click();
    A.match($("prompt").value,/Floating sunglasses/);
    d.querySelector("#gallery-grid .card .secondary").click();
    await waitFor(()=>copied.length===1);
    type("scrub","1.25");$("split").click();A.equal(d.querySelectorAll("#track-video .marker").length,1);
    type("setting-scale","125");A.equal($("visual").style.getPropertyValue("--scale"),"1.25");
    $("reset").click();A.equal($("visual").style.getPropertyValue("--scale"),"1");
    await waitFor(()=>!button().disabled);button().click();button().click();
    await waitFor(()=>$("status").textContent.includes("Simulation complete"));
    A.match($("balance").textContent,/195/);
    A.equal(d.querySelectorAll("#gallery-grid .card").length,5);
    d.querySelector('[data-mode="image"]').click();
    A.equal($("mode-heading").textContent,"Image");
    A.equal($("duration-controls").hidden,true);
    A.equal($("timeline").hidden,true);
    type("prompt","Studio still life");
    await waitFor(()=>!button().disabled);button().click();
    await waitFor(()=>$("status").textContent.includes("Simulation complete"));
    A.match($("balance").textContent,/187/);
    A.equal(network,0);
    A.deepEqual(errors,[]);
  }finally{dom.window.close();}
});
