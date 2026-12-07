(() => {
  "use strict";
  const previewFilm = /*PREVIEW_FILM*/ null;
  const previewMode = /*PREVIEW_MODE*/ false;
  const C=StudioContract;
  const $=id=>document.getElementById(id);
  const all=s=>[...document.querySelectorAll(s)];
  const request=previewMode ? C.createDemo() : C.createTransport({fetchFn:fetch.bind(window),page:location.href});
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const setStatus=t=>{$("status").textContent=t;};
  const formatSec=t=>{const s=Math.max(0,Math.floor(t || 0));return Math.floor(s/60)+":"+String(s%60).padStart(2,"0");};
  const templates=[
    {media:"video",title:"Night eyewear",mark:"∞",background:"radial-gradient(ellipse at 44% 43%,#646668,#1b1c1c 52%,#090909)",prompt:"Floating sunglasses against a seamless charcoal backdrop. Slow orbit, clean side lighting, crisp lens reflections."},
    {media:"video",title:"Coffee, in slow motion",mark:"◉",background:"radial-gradient(ellipse at 35% 30%,#7d6151,#302720 51%,#141111)",prompt:"A dark ceramic cup in soft morning light. A slow push toward curling steam, with a neat commercial end frame."},
    {media:"video",title:"Footwear drop",mark:"↝",background:"linear-gradient(133deg,#5b5e60,#202421 46%,#474b46)",prompt:"One sneaker turns against an architectural concrete backdrop. Soft shadows, focused styling, and a clean product close-up."},
    {media:"video",title:"Metal and light",mark:"◒",background:"radial-gradient(ellipse at 66% 37%,#79777b,#2b292d 38%,#181719 78%)",prompt:"A silver watch suspended in darkness. Controlled specular highlights reveal the crown and the brushed-metal bracelet."},
    {media:"image",title:"Clean packshot",mark:"▣",background:"linear-gradient(155deg,#727374,#1c1d20 57%,#3f4243)",prompt:"A graphite camera in a simple studio packshot, sharp logo detail, subtle reflection, and space for retail copy."},
    {media:"image",title:"Hotel dusk",mark:"▤",background:"linear-gradient(155deg,#81746d,#49484a 43%,#202324)",prompt:"An understated resort entrance at blue hour, warm interior accents, soft sky, and architectural editorial framing."},
    {media:"image",title:"Hero fabric",mark:"≋",background:"linear-gradient(142deg,#514850,#131415 53%,#69656e)",prompt:"Sculptural dark fabric catches a narrow beam of soft light. Museum-grade texture and ample negative space."},
    {media:"image",title:"Beauty still life",mark:"◇",background:"radial-gradient(ellipse at 64% 35%,#776e72,#373437 42%,#181719 76%)",prompt:"An opaque skincare bottle balanced on a stone plinth, soft daylight, natural surface detail and restrained styling."},
  ];
  const looks=[
    ["Cinematic","contrast(1.16) saturate(.78)","linear-gradient(140deg,#74717a,#343638 44%,#191c22)"],
    ["Artistic","saturate(1.28) hue-rotate(12deg)","linear-gradient(115deg,#7d686e,#2d303c,#4b544f)"],
    ["Retro","sepia(.36) saturate(.82)","linear-gradient(145deg,#9f8675,#484243 58%,#222)"],
    ["Sepia","sepia(.8)","linear-gradient(124deg,#ac9583,#5c4a40 56%,#302522)"],
    ["Minimal B&W","grayscale(1) contrast(1.2)","linear-gradient(125deg,#d1d1d1,#444 45%,#1b1b1b)"],
    ["Color Pop","saturate(1.74)","linear-gradient(140deg,#98756c,#443949 60%,#344843)"],
    ["Vibrant","saturate(1.5) brightness(1.14)","linear-gradient(125deg,#a29584,#445451 55%,#292a2e)"],
    ["Dark Mode","brightness(.69) contrast(1.16)","linear-gradient(120deg,#42434a,#161719 56%,#323335)"],
    ["VFX","contrast(1.44) grayscale(.37)","linear-gradient(146deg,#849095,#33384a 44%,#121313)"],
  ];
  const sliders=[
    ["x","X",-160,160,1,0,"px"],["y","Y",-160,160,1,0,"px"],
    ["scale","Scale",50,175,1,100,"%"],["rot","Rotation",-180,180,1,0,"°"],
    ["speed","Speed",.25,2,.25,1,"×"],["op","Opacity",0,100,1,100,"%"]
  ];
  const original=$("sample-art").cloneNode(true);
  let media="video",filter="video",auto=true,revision=0,quoted=null,debounce,quoteBusy=false,pending=null,selected=null;
  let mediaElement=null,mediaObjectURL=null, audioElement=null,audioURL=null, markers=[], activeLook=-1, resumeLocked=false;
  let currentTime=0, clock=null, rafAt=0, ref=null, gallery=[];
  const styles={};
  function brief(){
    return C.clean({prompt:$("prompt").value,media,aspect:$("aspect").value,seconds:$("duration").value,
      capability:auto?"product":"cinema",quality:$("quality").value,audio:media==="video"});
  }
  function redrawControls(){
    const matches=quoted?.key===JSON.stringify(brief());
    for(const button of all("[data-generate]")){
      button.disabled=quoteBusy || !!pending || !matches || !brief().prompt;
      button.textContent=matches?"Generate · "+quoted.data.credits+" tokens":"Generate";
    }
    $("retry").hidden=!pending || !!pending.inFlight || !resumeLocked;
    for(const control of all("[data-mode],#prompt,#ref-file,#duration,#quality,#aspect,#auto,#manual,#clear-ref")){
      control.disabled=!!pending;
    }
  }
  async function refreshQuote(){
    const v=++revision;
    const data=brief(), key=JSON.stringify(data);
    quoteBusy=true;quoted=null;redrawControls();
    try{
      const price=await C.quoteFor(request,data);
      if(v!==revision)return;
      quoted={key,data:price};
      $("quote").textContent=price.credits+" tokens per generation · "+price.held+" temporarily reserved.";
    }catch(err){
      if(v!==revision)return;
      $("quote").textContent=err.status===401?"Sign in to get a token quote.":"Couldn’t fetch the quote. Change a setting or retry.";
      if(err.status===401) setStatus("Sign in to Studio to generate media.");
    }finally{
      if(v===revision){quoteBusy=false;redrawControls();}
    }
  }
  function queueQuote(){
    revision++;quoted=null;quoteBusy=true;redrawControls();clearTimeout(debounce);
    debounce=setTimeout(refreshQuote,260);
  }
  async function balance(){
    try{
      const b=await request("token-balance");
      if(b.enabled && Number.isFinite(b.available)){
        $("balance").textContent=Number(b.available).toLocaleString()+" "+(previewMode?"fixture ":"")+"tokens available"+(b.reserved>0?" · "+b.reserved+" on hold":"")+".";
      }else $("balance").textContent="Wallet total unavailable here.";
    }catch{$("balance").textContent="Wallet total unavailable here.";}
  }
  function syncTimeline(){
    const duration=Number($("scrub").max) || 5;
    $("scrub").value=currentTime;$("position").value=formatSec(currentTime);
    $("track-video").style.setProperty("--playhead",(100*currentTime/duration)+"%");
    $("track-audio").style.setProperty("--playhead",(100*currentTime/duration)+"%");
  }
  function togglePlayUI(playing){
    $("play").textContent=playing?"❚❚":"▶";
    $("play").setAttribute("aria-label",playing?"Pause preview":"Play preview");
  }
  function stopClock(){
    if(clock!==null) cancelAnimationFrame(clock);
    clock=null;rafAt=0;togglePlayUI(false);
    if(audioElement)audioElement.pause();
  }
  function play(){
    if(mediaElement instanceof HTMLVideoElement){
      if(!mediaElement.paused){mediaElement.pause();return;}
      mediaElement.play().catch(()=>setStatus("Playback is unavailable. Try refreshing the result."));
      return;
    }
    if(clock!==null){stopClock();return;}
    if(currentTime>=Number($("scrub").max))currentTime=0;
    if(audioElement){audioElement.currentTime=Math.min(currentTime,audioElement.duration || currentTime);audioElement.play().catch(()=>{});}
    togglePlayUI(true);
    const tick=t=>{
      if(rafAt)currentTime+=(t-rafAt)/1000*Number(styles.speed.value);
      rafAt=t;
      if(currentTime>=Number($("scrub").max)){currentTime=Number($("scrub").max);syncTimeline();stopClock();return;}
      syncTimeline();clock=requestAnimationFrame(tick);
    };
    clock=requestAnimationFrame(tick);
  }
  function editMarkers(){
    $("track-video").replaceChildren(...markers.map(p=>{
      const mark=document.createElement("i");mark.className="marker";mark.style.left=(100*p/Number($("scrub").max))+"%";
      mark.title="Split marker at "+p.toFixed(2)+" seconds";return mark;
    }));
  }
  function seek(t){
    currentTime=Math.max(0,Math.min(Number($("scrub").max),Number(t)));syncTimeline();
    if(mediaElement instanceof HTMLVideoElement && Number.isFinite(mediaElement.duration)) mediaElement.currentTime=currentTime;
    if(audioElement && Number.isFinite(audioElement.duration))audioElement.currentTime=Math.min(currentTime,audioElement.duration);
  }
  function playback(node){
    node.playsInline=true;node.preload="metadata";
    node.addEventListener("loadedmetadata",()=>{
      if(mediaElement!==node)return;
      if(Number.isFinite(node.duration)) $("scrub").max=node.duration;
      syncTimeline();
    });
    node.addEventListener("timeupdate",()=>{if(mediaElement===node){currentTime=node.currentTime;syncTimeline();}});
    node.addEventListener("play",()=>{if(mediaElement!==node)return;togglePlayUI(true);if(audioElement){audioElement.currentTime=Math.min(node.currentTime,audioElement.duration || node.currentTime);audioElement.play().catch(()=>{});}});
    for(const event of ["pause","ended"]) node.addEventListener(event,()=>{if(mediaElement===node){togglePlayUI(false);if(audioElement)audioElement.pause();}});
    node.addEventListener("error",()=>{
      if(mediaElement===node && selected?.id){setStatus("Playback link may have expired. Refresh the existing result.");$("refresh-result").hidden=false;}
    });
  }
  function setVisual({type,url,label,reference=false}={}){
    const old=mediaElement;
    if(old instanceof HTMLVideoElement) old.pause();
    stopClock();currentTime=0;markers=[];editMarkers();
    $("scrub").max=$("duration").value;
    mediaElement=null;
    if(url){
      const node=document.createElement(type==="video"?"video":"img");
      mediaElement=node;
      node.alt=label || "";
      if(node.tagName==="VIDEO") playback(node);
      if(reference){node.classList.add("reference-film");node.muted=true;node.loop=true;}
      node.referrerPolicy="no-referrer";node.src=url;$("visual").replaceChildren(node);
    }else{$("visual").replaceChildren(original.cloneNode(true));}
    $("canvas-label").textContent=label || "Reference · floating eyewear";
    syncTimeline();updateTransforms();
    $("refresh-result").hidden=!(selected?.id && !selected.simulated);
  }
  function defaultVisual(){
    selected=null;
    if(previewFilm && media==="video") setVisual({type:"video",url:previewFilm,reference:true,label:"Reference film · floating eyewear"});
    else setVisual({label:"Illustrated reference · floating eyewear"});
  }
  function updateAspect(){
    $("canvas").style.setProperty("--media-aspect",$("aspect").value.replace(":"," / "));
    if(!mediaElement||mediaElement.tagName!=="VIDEO")$("scrub").max=$("duration").value;
    syncTimeline();editMarkers();
  }
  function setMode(value){
    if(pending || !["video","image"].includes(value))return;
    const changed=media!==value;
    media=value;$("mode-heading").textContent=media==="video"?"Video":"Image";
    $("duration-controls").hidden=$("timeline").hidden=$("reference-controls").hidden=media==="image";
    for(const node of all("[data-mode]"))node.setAttribute("aria-pressed",node.dataset.mode===media);
    if(changed){
      $("prompt").placeholder=media==="image"?"A studio packshot of a graphite camera, edge-lit on dark stone…":"A slow camera move around floating sunglasses, with a clean edge light…";
      defaultVisual();queueQuote();
    }
    filterGallery(value);updateAspect();
  }
  function updateTransforms(){
    const v=$("visual"), val=id=>Number(styles[id]?.value);
    v.style.setProperty("--x",val("x")+"px");v.style.setProperty("--y",val("y")+"px");
    v.style.setProperty("--scale",val("scale")/100);v.style.setProperty("--rot",val("rot")+"deg");v.style.setProperty("--op",val("op")/100);
    v.style.setProperty("--look",looks[activeLook]?.[1] || "none");
    if(mediaElement?.tagName==="VIDEO") mediaElement.playbackRate=val("speed");
    if(audioElement)audioElement.playbackRate=val("speed");
  }
  function setLook(index){
    activeLook=index;
    for(const node of all(".look"))node.setAttribute("aria-pressed",Number(node.dataset.look)===index);
    updateTransforms();
  }
  for(const [id,label,min,max,step,value,unit] of sliders){
    const row=document.createElement("div");row.className="slider-row";
    const text=document.createElement("label");text.htmlFor="setting-"+id;text.textContent=label;
    const input=document.createElement("input");Object.assign(input,{id:text.htmlFor,type:"range",min,max,step,value});
    const output=document.createElement("output");output.htmlFor=text.htmlFor;output.value=value+unit;
    input.addEventListener("input",()=>{output.value=input.value+unit;updateTransforms();});
    row.append(text,input,output);$("transforms").append(row);styles[id]=input;
  }
  for(const [index,item] of looks.entries()){
    const node=document.createElement("button");node.type="button";node.className="look";
    node.textContent=item[0];node.dataset.look=index;node.setAttribute("aria-pressed","false");node.style.setProperty("--look-bg",item[2]);
    node.addEventListener("click",()=>setLook(activeLook===index?-1:index));$("looks").append(node);
  }
  function setAuto(value){
    auto=value;
    $("auto").setAttribute("aria-pressed",String(auto));$("manual").setAttribute("aria-pressed",String(!auto));
    setStatus(auto?"Auto uses proGen’s product direction.":"Manual uses the cinematic direction; generation still starts only when you press Generate.");queueQuote();
  }
  async function start(){
    if(pending || quoteBusy || !quoted || quoted.key!==JSON.stringify(brief()))return;
    try{
      if(!globalThis.crypto?.randomUUID)throw new Error("Open Studio in a secure browser context to generate.");
      pending=C.prepare(brief(),quoted.data,media==="video"?ref:null,crypto.randomUUID());
      await runJob();
    }catch(error){setStatus(error.message);}
  }
  function renderResponse(result,entry){
    entry.simulated=result.kind==="simulation";entry.url=result.url;
    if(result.kind==="asset"){selected=entry;setVisual({type:entry.media,url:entry.url,label:"Generated "+entry.media});}
    else {defaultVisual();selected=entry;$("canvas-label").textContent="Simulation complete · reference shown";}
  }
  async function runJob(){
    const job=pending;
    if(!job || job.inFlight)return;
    resumeLocked=false;setStatus("Preparing existing request…");redrawControls();
    try{
      const response=await C.follow({request,job,notify:setStatus,pause:()=>wait(previewMode?300:2200)});
      switch(response.kind){
        case "simulation":
        case "asset":{
          const entry={media:job.body.media,title:response.kind==="simulation"?"Simulated "+job.body.media:"Generated "+job.body.media,prompt:job.body.prompt,id:job.id,mark:response.kind==="simulation"?"◇":"◈",background:"#272727"};
          renderResponse(response,entry);gallery=[entry,...gallery.filter(i=>i.id!==job.id)];
          filterGallery(entry.media);pending=null;
          setStatus(response.kind==="simulation"?"Simulation complete. No provider render was started.":"Result ready. "+(typeof response.credits==="number"?response.credits+" tokens settled.":""));
          break;
        }
        case "failed":pending=null;setStatus("Generation failed. No new job was started for you.");break;
        case "waiting":resumeLocked=true;setStatus(response.unknown?"Provider status is uncertain. Check this same request later.":"This request is still running. Resume to check the same job.");break;
      }
    }catch(err){
      if(err.status===409 && !job.id && /token price|quote/i.test(err.message)){
        pending=null;queueQuote();setStatus("The price changed. Review the new quote before submitting.");
      }else if(!job.id && [400,401,402,403,413,422].includes(err.status)){
        pending=null;setStatus(err.status===401?"Sign in to Studio, then try again.":err.message);
      }else{
        resumeLocked=true;setStatus((err.message||"Connection interrupted.")+" Resume to check this same request.");
      }
    }finally{redrawControls();await balance();}
  }
  async function refreshResult(entry=selected){
    if(!entry?.id || entry.simulated)return;
    try{renderResponse(await C.resultFor(request,entry.id),entry);setStatus("Playback refreshed for the existing result.");}
    catch(error){setStatus(error.message);}
  }
  function card(entry){
    const element=document.createElement("article");element.className="card";
    const visual=document.createElement("button");visual.type="button";visual.className="card-visual";
    visual.style.setProperty("--card-bg",entry.background);visual.setAttribute("aria-label",entry.id?"Open "+entry.title:"Use "+entry.title+" prompt");
    const mark=document.createElement("span");mark.textContent=entry.mark;mark.className="card-mark";mark.setAttribute("aria-hidden","true");
    const badge=document.createElement("span");badge.className="badge";badge.textContent=entry.simulated?"Simulation":entry.id?"Open result":"Reference";
    visual.append(mark,badge);
    visual.addEventListener("click",async()=>{
      if(pending)return;
      setMode(entry.media);
      if(entry.id){
        if(entry.simulated){defaultVisual();selected=entry;$("canvas-label").textContent="Simulation complete · reference shown";setStatus("This was a simulation, not a generated media asset.");}
        else await refreshResult(entry);
      }else{$("prompt").value=entry.prompt;queueQuote();$("prompt").focus();setStatus("Reference prompt loaded. Edit it or press Generate.");}
    });
    const meta=document.createElement("span");meta.className="card-meta";meta.textContent=entry.title;
    const prompt=document.createElement("p");prompt.textContent=entry.prompt;
    const copy=document.createElement("button");copy.type="button";copy.className="secondary";copy.textContent="Copy prompt";
    copy.addEventListener("click",async()=>{
      try{await navigator.clipboard.writeText(entry.prompt);copy.textContent="Copied!";setTimeout(()=>{copy.textContent="Copy prompt";},1000);}
      catch{setStatus("Clipboard unavailable. Select the prompt text to copy.");}
    });
    element.append(visual,meta,prompt,copy);return element;
  }
  function filterGallery(value){
    filter=value;
    for(const button of all("[data-filter]")) button.setAttribute("aria-pressed",button.dataset.filter===filter);
    $("gallery-grid").replaceChildren(...[...gallery,...templates].filter(en=>en.media===filter).map(card));
  }
  function dialog(title,body){
    $("dialog-title").textContent=title;$("dialog-content").textContent=body;$("info-dialog").showModal();
  }
  for(const c of all("[data-generate]"))c.addEventListener("click",start);
  for(const c of all("[data-mode]"))c.addEventListener("click",()=>setMode(c.dataset.mode));
  for(const c of all("[data-filter]"))c.addEventListener("click",()=>filterGallery(c.dataset.filter));
  for(const id of ["prompt","aspect","duration","quality"])$(id).addEventListener(id==="prompt"?"input":"change",()=>{updateAspect();queueQuote();});
  $("auto").addEventListener("click",()=>setAuto(true));$("manual").addEventListener("click",()=>setAuto(false));
  $("retry").addEventListener("click",runJob);$("refresh-result").addEventListener("click",()=>refreshResult());
  $("play").addEventListener("click",play);$("previous").addEventListener("click",()=>seek(0));$("next").addEventListener("click",()=>seek($("scrub").max));
  $("scrub").addEventListener("input",e=>seek(e.target.value));
  $("split").addEventListener("click",()=>{
    const p=Math.round(currentTime*100)/100;
    if(p<=0 || p>=Number($("scrub").max)){setStatus("Move the playhead inside the clip first.");return;}
    if(!markers.includes(p)){markers.push(p);markers.sort((a,b)=>a-b);editMarkers();}
    setStatus("Split marker set at "+p.toFixed(2)+" seconds.");
  });
  $("ref-file").addEventListener("change",e=>{
    ref=e.target.files[0]||null;
    if(ref && (!["image/jpeg","image/png"].includes(ref.type)||ref.size>5*1024*1024||ref.size===0)){
      ref=null;e.target.value="";setStatus("Pick a JPEG or PNG up to 5 MB.");
    }else if(ref){setStatus("Reference attached for the next video request.");}
    $("ref-name").textContent=ref?.name||"Add reference image";$("clear-ref").hidden=!ref;
  });
  $("clear-ref").addEventListener("click",()=>{ref=null;$("ref-file").value="";$("ref-name").textContent="Add reference image";$("clear-ref").hidden=true;});
  $("media-file").addEventListener("change",e=>{
    const file=e.target.files[0];
    if(!file||!/^image\/|^video\//.test(file.type))return;
    if(mediaObjectURL)URL.revokeObjectURL(mediaObjectURL);
    mediaObjectURL=URL.createObjectURL(file);selected=null;
    const type=file.type.startsWith("video/")?"video":"image";
    if(!pending&&media!==type)setMode(type);
    setVisual({type,url:mediaObjectURL,label:"Imported · "+file.name});
    setStatus("Media imported locally. Not uploaded or added to your account.");
  });
  $("audio-file").addEventListener("change",e=>{
    const file=e.target.files[0];if(!file||!file.type.startsWith("audio/"))return;
    if(audioElement)audioElement.pause();if(audioURL)URL.revokeObjectURL(audioURL);
    audioURL=URL.createObjectURL(file);audioElement=new Audio(audioURL);$("audio-label").textContent=file.name;
    updateTransforms();setStatus("Audio added locally to the preview track.");
  });
  $("reset").addEventListener("click",()=>{for(const [id,,,,,value] of sliders){styles[id].value=value;styles[id].dispatchEvent(new Event("input"));}setLook(-1);});
  $("export").addEventListener("click",()=>{
    const project={format:"progen-studio-project",version:1,media,prompt:$("prompt").value,aspect:$("aspect").value,
      duration:Number($("scrub").max),markers:[...markers],transform:Object.fromEntries(sliders.map(([id])=>[id,Number(styles[id].value)])),
      look:looks[activeLook]?.[0]||null,audioName:$("audio-file").files[0]?.name||null,
      note:"Project settings only; media and temporary URLs are not included."};
    const href=URL.createObjectURL(new Blob([JSON.stringify(project,null,2)],{type:"application/json"}));
    const link=document.createElement("a");link.href=href;link.download="progen-studio-project.json";link.click();setTimeout(()=>URL.revokeObjectURL(href),1000);
    setStatus("Project settings exported. No media was uploaded.");
  });
  $("jump-library").addEventListener("click",()=>$("gallery").scrollIntoView({block:"start"}));
  $("jump-settings").addEventListener("click",()=>$("quality").focus());
  $("notices").addEventListener("click",()=>dialog("Studio notifications",$("status").textContent));
  $("profile").addEventListener("click",()=>dialog("Your Studio session",previewMode?"Owner-only design preview. No account data or real wallet is connected.":$("balance").textContent));
  if(previewMode){
    $("mode-banner").textContent="PRIVATE REVIEW · Simulated generation and wallet. No production connection.";
    const note=document.createElement("div");note.className="mode-note";note.textContent="Private review · No provider calls";
    document.querySelector(".top").after(note);
  }
  defaultVisual();setMode("video");refreshQuote();balance();
})();
