const test=require("node:test");
const A=require("node:assert/strict");
const C=require("../studio/contract.js");
const video={prompt:"Rotate the glasses",media:"video",aspect:"16:9",seconds:5,quality:"standard",capability:"product",audio:true};
const quote={credits:45,held:54};
const token="studio-test-same-token";
const wid="gen-fixture-"+"a".repeat(32);
const file={type:"image/png",size:42};
const okay=body=>({ok:true,status:200,json:async()=>body});

test("API stays on the correct same-origin mount; no owner options are forwarded",async ()=>{
  let call;
  const q=C.createTransport({page:"https://example.test/progen/creative",fetchFn:async(...args)=>{call=args;return okay(quote);}});
  A.equal((await C.quoteFor(q,{...video,owner_live:true,provider:"paid"})).credits,45);
  A.equal(call[0],"https://example.test/progen/api/quote");
  A.equal(call[1].credentials,"same-origin");
  A.equal(JSON.parse(call[1].body).owner_live,undefined);
  A.equal(JSON.parse(call[1].body).provider,undefined);
  await A.rejects(()=>q("../../api/generate"),/Invalid API path/);
});
test("image generation has no duration; invalid or unquoted input fails closed",()=>{
  const job=C.prepare({...video,media:"image"},quote,null,token);
  A.equal(job.body.seconds,0);
  A.equal(job.body.media,"image");
  A.throws(()=>C.prepare({...video,media:"image"},quote,file,token),/JPEG or PNG/);
  A.throws(()=>C.prepare(video,null,null,token),/current quote/);
  A.throws(()=>C.prepare({...video,prompt:" "},quote,null,token),/prompt/);
});
test("image-to-video uploads once, submits with quote cap, then handles simulation as success",async ()=>{
  const seen=[];
  const job=C.prepare(video,quote,file,token);
  const request=async (p,b,f)=>{
    seen.push(p);
    if(p==="reference"){A.equal(f,file);return {image_url:"https://private.example/ref"};}
    if(p==="generate"){A.deepEqual(b,{...video,image_url:"https://private.example/ref",request_token:token,max_token_spend:45});return {workflow_id:wid};}
    if(p.startsWith("status"))return {stage:"done"};
    return {simulated:true,asset_url:null};
  };
  A.equal((await C.follow({request,job})).kind,"simulation");
  A.deepEqual(seen,["reference","generate","status/"+wid,"result/"+wid]);
});
test("duplicate clicks never start a double submission",async ()=>{
  let finish;
  const held=new Promise(r=>finish=r);
  let calls=0;
  const request=async path=>{
    if(path==="generate"){calls++;await held;return {workflow_id:wid};}
    return path.startsWith("status")?{stage:"done"}:{simulated:true};
  };
  const job=C.prepare(video,quote,null,token);
  const run=C.follow({request,job});
  A.equal((await C.follow({request,job})).kind,"busy");
  finish();
  A.equal((await run).kind,"simulation");
  A.equal(calls,1);
});
test("status and playback recovery are GETs for the existing ID",async ()=>{
  const seen=[];
  const job=C.prepare(video,quote,null,token);job.id=wid;
  const request=async p=>{seen.push(p);if(p.startsWith("status"))return {stage:"done"};return {asset_url:"https://private.example/video.mp4?fixture=1"};};
  A.equal((await C.follow({request,job})).kind,"asset");
  A.match((await C.resultFor(request,wid)).url,/fixture=1/);
  A.deepEqual(seen,["status/"+wid,"result/"+wid,"result/"+wid]);
});
test("request with unknown provider status waits without re-submitting",async ()=>{
  const job=C.prepare(video,quote,null,token);job.id=wid;
  const seen=[];
  const result=await C.follow({request:async p=>{seen.push(p);return {stage:"unknown",unknown:true};},job});
  A.deepEqual(result,{kind:"waiting",unknown:true});
  A.deepEqual(seen,["status/"+wid]);
});
test("before job ID, a lost response retries the exact token and payload",async ()=>{
  const job=C.prepare(video,quote,file,token), submissions=[];
  let uploads=0;
  const request=async(p,b)=>{
    if(p==="reference"){uploads++;return {image_url:"https://private.example/ref"};}
    if(p==="generate"){
      submissions.push({...b});
      if(submissions.length===1)throw new TypeError("network interrupted");
      return {workflow_id:wid};
    }
    return p.startsWith("status")?{stage:"done"}:{simulated:true};
  };
  await A.rejects(()=>C.follow({request,job}),/interrupted/);
  await C.follow({request,job});
  A.equal(uploads,1);A.deepEqual(submissions[0],submissions[1]);
});
test("invalid result URLs are rejected; signed-out response is surfaced",async ()=>{
  await A.rejects(()=>C.resultFor(async()=>({asset_url:"file:///private.mp4"}),wid),/Playback is unavailable/);
  await A.rejects(()=>C.resultFor(async()=>({asset_url:null}),wid),/Playback is unavailable/);
  await A.rejects(()=>C.resultFor(async()=>({asset_url:"https://user:pass@example.com/x"}),wid),/Playback is unavailable/);
  const q=C.createTransport({page:"https://example.test/creative",fetchFn:async()=>({ok:false,status:401,json:async()=>({error:"not signed in"})})});
  await A.rejects(()=>C.quoteFor(q,video),{status:401,message:"not signed in"});
});
test("local preview fixture settles one wallet debit without network",async ()=>{
  const request=C.createDemo();
  const job=C.prepare(video,quote,null,token);
  A.equal((await request("token-balance")).available,240);
  const result=await C.follow({request,job});
  A.equal(result.kind,"simulation");
  await C.resultFor(request,job.id);
  A.equal((await request("token-balance")).available,195);
});
