/* Transport and job state. Never sends an owner/paid override. */
const StudioContract = (() => {
  class StudioError extends Error {
    constructor(message, status) { super(message); this.status = status; }
  }
  function createTransport({fetchFn, page}) {
    const origin = new URL(page);
    const base = new URL(".", origin);
    return async (path, body, file) => {
      const url = new URL("api/" + path, base);
      if (url.origin !== origin.origin || !url.href.startsWith(new URL("api/",base).href)) {
        throw new StudioError("Invalid API path");
      }
      const options = {credentials:"same-origin",cache:"no-store",redirect:"error"};
      if(file || body) {
        options.method="POST";
        options.headers={"Content-Type":file ? file.type : "application/json"};
        options.body=file || JSON.stringify(body);
      }
      const response=await fetchFn(url.href,options);
      let json={};
      try { json=await response.json(); } catch { /* error mapped below */ }
      if (!response.ok) throw new StudioError(json.error || ("Studio returned " + response.status),response.status);
      if(!json || typeof json!=="object") throw new StudioError("Invalid Studio response.");
      return json;
    };
  }
  const clean = b => ({
    prompt:String(b.prompt || "").trim(), media:b.media, aspect:b.aspect,
    seconds:b.media==="image" ? 0 : Number(b.seconds), quality:b.quality,
    capability:b.capability, audio:Boolean(b.audio),
  });
  const quoteFor = async (request, brief) => {
    const data=await request("quote",clean(brief));
    if (!Number.isInteger(data.credits) || data.credits<0 || !Number.isInteger(data.held) || data.held<data.credits) {
      throw new StudioError("No valid quote. Retry before generating.");
    }
    return data;
  };
  function prepare(brief, quote, file, token) {
    const b=clean(brief);
    if(!b.prompt || b.prompt.length>2000) throw new StudioError("Enter a prompt of 1–2,000 characters.");
    if(typeof token!=="string" || token.length<16) throw new StudioError("A secure session is required.");
    if(!Number.isInteger(quote?.credits) || quote.credits<0) throw new StudioError("Confirm a current quote first.");
    if(file && (b.media!=="video" || !["image/jpeg","image/png"].includes(file.type) || file.size>5*1024*1024 || file.size===0)) {
      throw new StudioError("Choose a JPEG or PNG between 1 byte and 5 MB.");
    }
    return {body:Object.assign(b,{request_token:token,max_token_spend:quote.credits}),file,id:null,inFlight:false};
  }
  const idPart = id => {
    if(typeof id!=="string" || !/^gen-[A-Za-z0-9_.:-]{1,128}-[0-9a-f]{32}$/.test(id)) {
      throw new StudioError("No valid job ID. Resume this request rather than starting another.");
    }
    return encodeURIComponent(id);
  };
  async function resultFor(request,id) {
    const data=await request("result/"+idPart(id));
    if(data.simulated===true) return {kind:"simulation",url:null,credits:data.credits_charged};
    let url=null;
    try { url=new URL(data.asset_url); } catch { /* checked below */ }
    if(!url || url.protocol!=="https:" || url.username || url.password) {
      throw new StudioError("Playback is unavailable. Refresh this result; don't run another generation.");
    }
    return {kind:"asset",url:url.href,credits:data.credits_charged};
  }
  async function follow({request, job, notify=()=>{}, pause=()=>Promise.resolve(), limit=60}) {
    if(job.inFlight) return {kind:"busy"};
    job.inFlight=true;
    try {
      if(!job.id) {
        if(job.file && !job.body.image_url) {
          notify("Uploading the reference…");
          const upload=await request("reference",null,job.file);
          let u;
          try {u=new URL(upload.image_url);} catch {}
          if(!u || u.protocol!=="https:" || u.username || u.password) throw new StudioError("Reference upload did not return a valid HTTPS URL.");
          job.body.image_url=u.href;
        }
        const submitted=await request("generate",job.body);
        idPart(submitted.workflow_id);
        job.id=submitted.workflow_id;
      }
      for(let i=0;i<limit;i++) {
        const current=await request("status/"+idPart(job.id));
        if(current.stage==="done") return resultFor(request,job.id);
        if(current.stage==="failed") return {kind:"failed",url:null};
        if(current.unknown===true || ["unknown","escalated"].includes(current.stage)) return {kind:"waiting",unknown:true};
        const stages={reserving:"Reserving preview tokens",submitting:"Sending request",rendering:"Generating preview",storing:"Saving result",settling:"Settling tokens"};
        const p=Number.isFinite(current.pct) ? " · "+Math.max(0,Math.min(100,Math.round(current.pct)))+"%" : "";
        notify((stages[current.stage] || "Queued")+p);
        if(i+1<limit) await pause();
      }
      return {kind:"waiting"};
    } finally {job.inFlight=false;}
  }
  function createDemo() {
    const jobs=new Map(),tokens=new Map();
    let available=240;
    return async (path,body) => {
      if(path==="token-balance")return {enabled:true, available,reserved:0};
      if(path==="quote"){
        const credits=body.media==="image"?8:Math.ceil(body.seconds/5)*45;
        return {credits,held:Math.ceil(credits*1.2),summary:"Local fixture"};
      }
      if(path==="reference")return {image_url:"https://reference.invalid/local-fixture.png"};
      if(path==="generate") {
        if(tokens.has(body.request_token)) return {workflow_id:tokens.get(body.request_token)};
        if(body.max_token_spend>available) throw new StudioError("Not enough fixture tokens.",402);
        const id="gen-preview-"+crypto.randomUUID().replaceAll("-","");
        const cost=body.max_token_spend;
        jobs.set(id,{polls:0,cost,settled:false});tokens.set(body.request_token,id);
        return {workflow_id:id};
      }
      const [action,id]=path.split("/");
      const job=jobs.get(id);
      if(!job) throw new StudioError("That fixture job isn't in this session.",404);
      if(action==="status") {
        const stages=["reserving","rendering","storing","done"];
        const stage=stages[Math.min(job.polls++,stages.length-1)];
        return {stage,pct:Math.min(100,job.polls*25)};
      }
      if(action==="result") {
        if(!job.settled){available-=job.cost;job.settled=true;}
        return {asset_url:null,simulated:true,credits_charged:job.cost};
      }
      throw new StudioError("Unknown fixture route.",404);
    };
  }
  return {StudioError,createTransport,createDemo,clean,quoteFor,prepare,resultFor,follow};
})();
if(typeof module!=="undefined") module.exports=StudioContract;
