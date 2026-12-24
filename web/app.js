'use strict';
const $ = id => document.getElementById(id);
const show = (id, yes=true) => $(id).hidden=!yes;
const el = (tag, cls='', text='') => {
  const n=document.createElement(tag); n.className=cls; n.textContent=text; return n;
};
const engines={claude:'Claude',codex:'Codex',antigravity:'Antigravity',dsh:'DSH',gemini:'Gemini',opencode:'OpenCode',cursor:'Cursor',aider:'Aider'};
let hasClipboard=false, hasVoice=false;
let runners=[],engineSignature='',catalog=[];
const labels={succeeded:'已完成',failed:'未完成',stopped:'已停止',queued:'排队中',running:'执行中',interrupted:'已中断'};
const active=x=>['queued','running'].includes(x?.status);
const compact=n=>n?Intl.NumberFormat('en',{notation:'compact',maximumFractionDigits:1}).format(n):'—';
const baseName=s=>s?.split(/[\\/]/).filter(Boolean).pop()||'AI';
const phrases=['汇报当前进展与阻塞点','运行测试并修到全绿','总结刚才改动并列文件清单','继续推进下一步'];
const paths={
  bell:'M4 17c-1 0-1.2-1-.6-1.8C5 13.4 5.5 11 5.5 9a6.5 6.5 0 1 1 13 0c0 2 .5 4.4 2.1 6.2.6.8.4 1.8-.6 1.8ZM9.5 20a2.8 2.8 0 0 0 5 0',
  quiet:'M3 3l18 18M6 6c-.8 1.2-.5 3-.7 4.6-.3 2.3-1.3 4-2.3 5.4l1 1h13M9.5 20a2.8 2.8 0 0 0 5 0M10 3a6.5 6.5 0 0 1 8.5 6c0 1.5.2 3 .8 4.5',
  alert:'M12 3 2 20h20ZM12 9v5m0 2.8v.2',
  interrupted:'M8 7v10m8-10v10',
  failure:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM12 7v6m0 3v.3',
  done:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM8 12l3 3 5-6',
  allRead:'M2 12l5 5 10-11M10 15l3 3L23 7',
  trash:'M3 6h18M9 6V3h6v3M5 6l1 13a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2l1-13M10 10v7m4-7v7',
  wave:'M3 10v4m4-8v12m5-15v18m5-14v10m4-7v4',
  relay:'M3 7h17l-4-4m5 14H4l4 4M4 17l4-4m12-6-4 4',
  upload:'M12 16V3M7 8l5-5 5 5M4 14v5q0 2 2 2h12q2 0 2-2v-5',
  clipboard:'M9 4H6q-2 0-2 2v14a2 2 0 0 0 2 2h12q2 0 2-2V6q0-2-2-2h-3M9 2h6v5H9zM8 12h8M8 16h5',
  mic:'M8.5 5.5a3.5 3.5 0 1 1 7 0V11a3.5 3.5 0 0 1-7 0ZM5 10.5v.5a7 7 0 0 0 14 0v-.5M12 18v4m-3 0h6',
  download:'M12 3v12m-5-5 5 5 5-5M4 15v4q0 2 2 2h12q2 0 2-2v-4',
  next:'M9 5l7 7-7 7',
  search:'M17 17l5 5 M19 10.5a8.5 8.5 0 1 1-17 0 8.5 8.5 0 1 1 17 0',
  lock:'M7 10V7a5 5 0 0 1 10 0v3 M5 10h14a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1v-9a1 1 0 0 1 1-1 M12 14v3',
  moon:'M21 14.2A9.4 9.4 0 0 1 9.8 3 9.4 9.4 0 1 0 21 14.2Z',
  sun:'M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0 M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M19 5l-1.5 1.5m-11 11L5 19',
  refresh:'M20 4v5h-5M4 20v-5h5M20 9a8.4 8.4 0 0 0-15.8-.8M4 15a8.4 8.4 0 0 0 15.8.8',
  chat:'M9 19H7l-4 3 1-6a9 9 0 0 1 8-14c5 0 9 3.6 9 8.5S17 19 12 19H9 M8 9h8m-8 4h5',
  jobs:'M5 3h14q2 0 2 2v14q0 2-2 2H5q-2 0-2-2V5q0-2 2-2 M7 9l1 1 2-3m3 2h4M7 15l1 1 2-3m3 2h4',
  plus:'M12 4v16M4 12h16',close:'M6 6l12 12M6 18 18 6',back:'M15 5l-7 7 7 7',
  folder:'M2 7V5q0-1 1-1h6l3 3h9q1 0 1 1v11q0 1-1 1H3q-1 0-1-1ZM2 10h20',
  down:'M12 3v17M5 13l7 7 7-7',up:'M12 21V4M5 11l7-7 7 7',chevron:'M5 9l7 7 7-7',
  gear:'M10 2h4l.7 2.6 2.2 1.2 2.5-.7 2 3.6-1.9 1.9v2.8l1.9 1.9-2 3.6-2.5-.7-2.2 1.2L14 22h-4l-.7-2.6-2.2-1.2-2.5.7-2-3.6 1.9-1.9v-2.8L2.6 8.7l2-3.6 2.5.7 2.2-1.2ZM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  spark:'M9 4q1.4 7.5 7 9-5.6 1.5-7 9-1.4-7.5-7-9Q7.6 11.5 9 4ZM18 2v7m-3.5-3.5h7',
  stop:'M6 5h12q1 0 1 1v12q0 1-1 1H6q-1 0-1-1V6q0-1 1-1Z',
  copy:'M8 8h13v13H8zM15 5V3H3v12h2',check:'M4 12l5 5L20 6',tools:'M14 6a5 5 0 0 0-6 6l-5 5a2.8 2.8 0 0 0 4 4l5-5a6 6 0 0 0 8-7l-4 4-4-4 4-4Z',
  terminal:'M5 4h14q3 0 3 3v10q0 3-3 3H5q-3 0-3-3V7q0-3 3-3Z M7 9l3 3-3 3m6 0h4',
  note:'M5 3h10l4 4v14H5zM9 11h6m-6 4h5',
  claude:Array.from({length:14},(_,i)=>{const a=i*Math.PI/7;return `M12 12l${Math.cos(a)*(i%3?9:10)} ${Math.sin(a)*(i%3?9:10)}`}).join(''),
  codex:'M12 2 21 7v10l-9 5-9-5V7z M8 9l3 3-3 3m5 0h3',
  antigravity:'M2 19c5-1 6-14 10-14s5 13 10 14M6 17c4-5 8-5 12 0M12 13v-3',
  dsh:'M3 5h18v14H3z M7 9l3 3-3 3m6 0h4'
};
function icon(k){
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
  for(const [a,v] of Object.entries({viewBox:'0 0 24 24',fill:'none',stroke:'currentColor','stroke-linecap':'round','stroke-linejoin':'round','stroke-width':k==='claude'?2.2:1.75,'aria-hidden':'true'}))svg.setAttribute(a,v);
  const p=document.createElementNS(svg.namespaceURI,'path');p.setAttribute('d',paths[k]);svg.append(p);return svg;
}
function emblem(k){const i=el('i','emblem '+k);i.append(icon(paths[k]?k:'dsh'));return i}
function button(text,fn,cls=''){const b=el('button',cls,text);b.type='button';b.onclick=run(fn);return b}
document.querySelectorAll('[data-icon]').forEach(n=>n.prepend(icon(n.dataset.icon)));
let version=0,tab='sessions',current=null,filter='',allEmpty=false,items=[],limit=40,oldY=0;
let stream=null,cursor='',before=0,historyKey='',noticeTimer,projects=[],pending='',sending=false,checking=0;
let engine='claude',sheet='',plan=null,authenticating=false,ready=false;
let voice=null, mediaEnabled=false;
const VOICE_LIMIT=15*1024*1024;
const run=fn=>async(...args)=>{try{await fn(...args)}catch(e){toast(e.message)}};
function toast(s){
  const n=$('notice');clearTimeout(noticeTimer);n.classList.remove('leaving');n.textContent=s;show('notice');
  noticeTimer=setTimeout(()=>{
    n.classList.add('leaving');noticeTimer=setTimeout(()=>show('notice',false),reduced.matches?0:180);
  },3200);
}
async function api(path,data){
  const options=data?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)}:{};
  if(!data&&typeof globalThis.AbortSignal?.timeout==='function')options.signal=AbortSignal.timeout(30000);
  const r=await fetch('/api/'+path,options);
  const body=await r.json();if(!r.ok){if(r.status===401&&path!=='login')lock();throw Error(body.error||'请求失败')}return body;
}
const reduced=matchMedia('(prefers-reduced-motion: reduce)');
function enter(node,from='translateY(7px)',duration=190){
  if(!reduced.matches&&node.animate)node.animate([
    {opacity:0,transform:from},{opacity:1,transform:'none'}
  ],{duration,easing:'cubic-bezier(.2,.76,.23,1)'});
}
function dismiss(dialog){
  if(!dialog.open||dialog.classList.contains('leaving'))return;
  if(reduced.matches){dialog.close();return}
  dialog.classList.add('leaving');
  const finish=()=>{if(dialog.classList.contains('leaving'))dialog.close()};
  const animation=dialog.getAnimations().find(a=>a.effect?.target===dialog&&!a.effect.pseudoElement);
  if(animation)animation.finished.then(finish,finish);else finish();
}
for(const dialog of [$('drawer'),$('lightbox')]){
  dialog.addEventListener('close',()=>dialog.classList.remove('leaving'));
  dialog.addEventListener('cancel',e=>{e.preventDefault();if(!sending)dismiss(dialog)});
}

let relayEnabled=false,relayEpoch=0,relayStamp='',transferring=false;
const transferQueue=[];
const relayLimit=200*1024*1024;
function readableSize(bytes){
  if(bytes<1024)return bytes+' B';
  return bytes<1024*1024?(bytes/1024).toFixed(1)+' KiB':(bytes/1024/1024).toFixed(2)+' MiB';
}
function relayAsset(x){
  const download='/api/relay/file?id='+encodeURIComponent(x.id);
  return {src:download+'&inline=1',download,name:x.name,path:'天枢中转 / '+x.name,video:x.mime?.startsWith('video/')};
}
async function copyText(text){
  try{await navigator.clipboard.writeText(text);return}catch{}
  const temp=el('textarea','copy-fallback');temp.value=text;temp.readOnly=true;
  document.body.append(temp);temp.focus();temp.select();temp.setSelectionRange(0,text.length);
  try{if(!document.execCommand('copy'))throw Error('请长按文字手动复制')}
  finally{temp.remove()}
}
function relayCard(x,images){
  const card=el('article','relay-card');card.dataset.id=x.id;
  const meta=el('div','bar relay-meta');
  const label=x.kind==='text'?'文本':x.mime?.startsWith('image/')?'图片':x.mime?.startsWith('video/')?'视频':'文件';
  meta.append(icon(x.kind==='text'?'note':'folder'),el('strong','',label),el('span','grow',x.source),el('time','',relative(x.time)));
  const actions=el('div','bar relay-actions');card.append(meta);
  if(x.kind==='text'){
    const body=el('div','relay-body',x.text);card.append(body);
    const copy=button('复制',async()=>{
      await copyText(x.text);copy.replaceChildren(icon('check'),'已复制');enter(copy,'scale(.94)');
      setTimeout(()=>copy.replaceChildren(icon('copy'),'复制'),1400);
    },'relay-copy');copy.prepend(icon('copy'));
    const push=button('推到电脑',async()=>{
      push.disabled=true;
      try{await api('relay/host-push',{id:x.id});toast('已写入电脑剪贴板')}
      finally{push.disabled=false}
    },'host-push');actions.append(copy);if(hasClipboard)actions.append(push);
  }else{
    const asset=relayAsset(x);
    if(label==='图片'||label==='视频'){
      const item=asset.video?asset:images.find(i=>i.src===asset.src);
      const wrap=el('div','relay-preview'),preview=el(asset.video?'video':'img');
      if(asset.video){preview.controls=true;preview.playsInline=true;preview.preload='metadata';wrap.append(preview)}
      else{
        const zoom=button('',()=>openImage(images,item),'thumb');zoom.setAttribute('aria-label','查看大图 '+x.name);
        preview.alt=x.name;preview.loading='lazy';preview.decoding='async';zoom.append(preview);wrap.append(zoom);
      }
      preview.onerror=()=>{item.failed=true;wrap.replaceChildren(el('span','unavailable','无法预览，可下载查看'))};
      preview.src=asset.src;card.append(wrap);
    }
    card.append(el('strong','relay-name',x.name));
    const ext=x.name.includes('.')?x.name.split('.').pop().slice(0,14).toUpperCase():'文件';
    card.append(el('div','relay-size',`${ext} · ${readableSize(x.size)}`));
    const link=el('a','relay-download','下载');downloadLink(link,asset);link.prepend(icon('download'));actions.append(link);
  }
  const archive=button('归档',async()=>{
    archive.disabled=true;
    try{await api('relay/archive',{id:x.id});toast('已移入电脑回收目录');await refreshRelay()}
    finally{archive.disabled=false}
  },'archive');actions.append(archive);card.append(actions);return card;
}
async function refreshRelay(){
  if(!relayEnabled||tab!=='relay'||current||$('app').hidden)return;
  const seq=++relayEpoch;
  try{
    const data=await api('relay');if(seq!==relayEpoch||tab!=='relay'||current||$('app').hidden)return;
    const list=$('relayList'),rows=data.items;
    $('count').textContent=rows.length;
    $('hostPull').disabled=!data.clipboard?.available;
    $('relayState').textContent=rows.length?'':'暂无内容，可粘贴文字或上传文件';
    const stamp=rows.map(x=>x.id).join(',');
    if(stamp===relayStamp){list.querySelectorAll('time').forEach((n,i)=>n.textContent=relative(rows[i].time));return}
    const images=rows.filter(x=>x.mime?.startsWith('image/')).map(relayAsset);
    const existing=new Map([...list.children].map(card=>[card.dataset.id,card]));
    const ids=new Set(rows.map(x=>x.id));
    for(const [id,card] of existing)if(!ids.has(id))card.remove();
    let anchor=list.firstElementChild;
    for(const x of rows){
      let card=existing.get(x.id);
      if(!card){card=relayCard(x,images);list.insertBefore(card,anchor);enter(card)}
      else{
        card.querySelector('time').textContent=relative(x.time);
        const thumb=card.querySelector('.thumb');
        if(thumb)thumb.onclick=()=>openImage(images,images.find(i=>i.src===relayAsset(x).src));
        if(card!==anchor)list.insertBefore(card,anchor);
      }
      anchor=card.nextElementSibling;
    }
    relayStamp=stamp;
  }catch(e){if(seq===relayEpoch)$('relayState').textContent='同步失败 · '+e.message}
}
function progress(name,percent){
  show('uploadStatus');$('uploadLabel').textContent=`${name} · ${percent}%`;
  $('uploadBar').style.transform=`scaleX(${percent/100})`;
  $('uploadStatus').setAttribute('aria-valuenow',String(percent));
}
function sendFile(file){
  return new Promise((resolve,reject)=>{
    const xhr=new XMLHttpRequest();xhr.open('POST','/api/relay/file');
    xhr.setRequestHeader('X-File-Name',encodeURIComponent(file.name));xhr.responseType='json';
    xhr.upload.onprogress=e=>{if(e.lengthComputable&&e.total)progress(file.name,Math.floor(100*e.loaded/e.total))};
    xhr.onload=()=>{
      if(xhr.status===401)lock();
      if(xhr.status>=200&&xhr.status<300)resolve();else reject(Error(xhr.response?.error||'上传失败'));
    };
    xhr.onerror=xhr.onabort=()=>reject(Error('上传中断，请检查网络后重试'));
    xhr.send(file);
  });
}
async function upload(files){
  if(tab!=='relay'||current||!relayEnabled||$('app').hidden)return;
  transferQueue.push(...files);if(transferring)return;
  transferring=true;const errors=[];
  try{
    while(transferQueue.length&&!$('app').hidden){
      const file=transferQueue.shift();progress(file.name,0);
      try{
        if(file.size>relayLimit)throw Error('超过 200 MiB');
        await sendFile(file);progress(file.name,100);await refreshRelay();
      }catch(e){errors.push(file.name+'：'+e.message)}
    }
    if(!$('app').hidden)toast(errors.length?errors.join('；'):'上传完成');
  }finally{transferring=false;show('uploadStatus',false)}
}
$('relay').onclick=run(()=>home('relay'));
$('relaySend').onclick=run(async()=>{
  const text=$('relayText').value;
  if(!text.trim())return $('relayText').focus();
  if(new TextEncoder().encode(text).length>500*1024)return toast('文字上限 500 KB');
  $('relaySend').disabled=true;
  try{
    const row=await api('relay/text',{text,to_host:$('toHost').checked});
    if(text===$('relayText').value)$('relayText').value='';
    $('toHost').checked=false;toast(row.warning||'已发送到中转');await refreshRelay();
  }finally{$('relaySend').disabled=false}
});
$('hostPull').onclick=run(async()=>{
  $('hostPull').disabled=true;
  try{await api('relay/host-pull',{});toast('已从电脑剪贴板抓取');await refreshRelay()}
  finally{$('hostPull').disabled=false}
});
$('pickFiles').onclick=()=>$('relayFiles').click();
$('relayFiles').onchange=e=>{const files=Array.from(e.target.files);e.target.value='';if(files.length)upload(files)};
for(const type of ['dragover','drop'])$('relayPanel').addEventListener(type,e=>{
  e.preventDefault();if(type==='drop'&&e.dataTransfer.files.length)upload(Array.from(e.dataTransfer.files));
});
document.addEventListener('paste',e=>{
  if(tab!=='relay'||current||$('drawer').open||$('lightbox').open||$('app').hidden)return;
  const files=Array.from(e.clipboardData?.files||[]);
  if(files.length){e.preventDefault();upload(files)}
});

let studioEnabled=false,dictEpoch=0,studioSession=0,studioBusy=false,dictDirty=false;
let dictSettings=null,dictStyle='',dictNames={},providerNames={},dictDraft=null,dictSide='polished';
const editor=$('studioText');
function studioChoice(){return {provider:$('studioProvider').value,style:dictStyle}}
function chooseStyle(id){
  dictStyle=id;
  for(const b of $('studioStyles').children)b.setAttribute('aria-pressed',String(b.dataset.id===id));
  const provider=$('studioProvider').value;
  const missing=$('studioProvider').selectedOptions[0]?.disabled;

  $('studioPrivacy').textContent=missing?'未配置，仅保留原文':'文字和热词将发送至所选服务';
  studioControls();
}
function studioControls(){
  const busy=studioBusy||voice?.id==='studioText',empty=!editor.value.trim();
  $('studioTextMic').disabled=studioBusy||!dictSettings||!!(voice&&!voice.recording);
  $('studioHint').textContent=voice?.id==='studioText'?(voice.recording?'点按停止':'处理中…'):hasVoice?'点按录音':'文字润色';
  for(const b of [$('studioProvider'),...$('studioStyles').children,$('saveStudio')])b.disabled=!!busy||!dictSettings;
  for(const id of ['studioClear','studioCopy','studioPush','studioTask','polishText'])$(id).disabled=empty||!!busy;
  $('polishText').disabled ||= !dictSettings;
  $('polishText').textContent=studioBusy?'润色中…':dictDraft?'重新润色':'润色';
  editor.readOnly=!!busy;
  for(const [id,side] of [['compareRaw','raw'],['compareDone','polished']]){
    $(id).disabled=!dictDraft||!!busy;$(id).setAttribute('aria-pressed',String(dictSide===side));
  }
}
function studioDraft(row){
  dictDraft=row?{raw:row.raw,polished:row.text||row.polished||row.raw}:null;
  dictSide='polished';editor.value=dictDraft?.polished||'';
  $('studioState').textContent=!row?'':(row.degraded?'润色暂不可用，已保留原文':`已润色 · ${dictNames[row.style]||row.style} · ${providerNames[row.provider]||row.provider} · ${Number(row.polish_seconds||0).toFixed(2)} 秒`);
  if(row?.warning)$('studioState').textContent+=' · '+row.warning;
  studioControls();if(row)enter(editor);
}
function studioCompare(side){dictSide=side;editor.value=dictDraft[side];studioControls()}
$('compareRaw').onclick=()=>studioCompare('raw');$('compareDone').onclick=()=>studioCompare('polished');
$('studioClear').onclick=()=>studioDraft(null);
editor.oninput=()=>{
  if(dictDraft){
    dictDraft[dictSide]=editor.value;
    dictDraft.edited=dictSide;
    $('studioState').textContent='编辑仅保留在此设备，重润将使用编辑后的文字';
  }else $('studioState').textContent='';
  studioControls();
};
async function pushDict(text){
  const row=await api('relay/text',{text,to_host:true});toast(row.warning||'已写入电脑剪贴板，并存入中转');
}
async function copyDict(text){await copyText(text);toast('已复制')}
$('studioCopy').onclick=run(()=>copyDict(editor.value));$('studioPush').onclick=run(()=>pushDict(editor.value));
$('studioTask').onclick=run(async()=>{
  const text=editor.value;if(text.length>$('prompt').maxLength)throw Error('任务文字过长，请分段发送');
  await openSheet('new');$('prompt').value=text;$('prompt').dispatchEvent(new Event('input',{bubbles:true}));$('prompt').focus();
});
async function polishText(raw){
  if(studioBusy||voice||!raw.trim()||!dictSettings)return;
  const session=studioSession;studioBusy=true;studioControls();$('studioState').textContent='正在润色…';
  try{
    const row=await api('polish',{text:raw,...studioChoice(),source:'studio',save:true});
    if(session!==studioSession)return;
    studioDraft(row);await refreshStudio();
  }catch(e){if(session===studioSession)$('studioState').textContent=e.message}
  finally{if(session===studioSession){studioBusy=false;studioControls()}}
}
$('polishText').onclick=()=>polishText(dictDraft&&!dictDraft.edited?dictDraft.raw:editor.value);
function dictCard(row){
  const card=el('article','dict-card');card.dataset.id=row.id;
  const text=row.polished||row.raw,meta=el('div','bar relay-meta');
  meta.append(el('strong','',dictNames[row.style]||row.style),el('span','',row.degraded?'保留原文':providerNames[row.provider]||'仅转写'),el('span','grow',({web:'输入框',hotkey:'电脑热键',studio:'语修'})[row.source]||'语修'),el('time','',relative(row.created)));
  const raw=el('details'),summary=el('summary','','原文');summary.append(icon('chevron'));raw.append(summary,el('p','relay-body',row.raw));
  const actions=el('div','bar relay-actions');
  actions.append(button('复制',()=>copyDict(text),'dict-copy'),...(hasClipboard?[button('推到电脑',()=>pushDict(text),'dict-push')]:[]),button('重润',async()=>{
    if(studioBusy||voice)return;
    scrollTo(0,0);await polishText(row.raw);
  }),button('归档',async e=>{
    const b=e.currentTarget;b.disabled=true;
    try{await api('dictation/archive',{id:row.id});toast('已归档到电脑');await refreshStudio()}
    finally{b.disabled=false}
  },'archive'));
  card.append(meta,el('div','relay-body',text),raw,actions);return card;
}
function studioData(data){
  dictSettings=data.settings;const s=dictSettings;
  if(!$('studioStyles').childElementCount){
    for(const {id,name} of data.styles){
      dictNames[id]=name;const b=button(name,()=>{dictDirty=true;chooseStyle(id)});b.dataset.id=id;$('studioStyles').append(b);
    }
    for(const {id,name,configured} of data.providers){
      providerNames[id]=name;const o=new Option(name,id);o.disabled=!configured;$('studioProvider').add(o);
    }
  }
  if(!dictDirty){
    $('studioProvider').value=s.provider;chooseStyle(s.style);
    $('autoPolish').checked=s.auto_polish;$('hotwords').value=s.hotwords.join('、');
    $('hotkeyEnabled').checked=s.hotkey_enabled;$('hotkey').value=s.hotkey;$('selectionHotkey').value=s.selection_hotkey;$('dictBeep').checked=s.beep;
  }
  $('dictDefault').textContent=`${dictNames[s.style]} · ${providerNames[s.provider]}`;
  $('hotkeyState').textContent=({disabled:'电脑快捷键已关闭',active:'电脑快捷键已启用',error:'暂时无法启用，请检查电脑端音频与快捷键。',waiting:'正在等待电脑端接管…'})[data.hotkey_status]||'';
  const list=$('dictList'),existing=new Map([...list.children].map(n=>[n.dataset.id,n]));
  let anchor=list.firstElementChild;
  for(const row of data.items){
    let card=existing.get(row.id);
    if(!card){card=dictCard(row);list.insertBefore(card,anchor);enter(card)}
    else{existing.delete(row.id);if(card!==anchor)list.insertBefore(card,anchor);card.querySelector('time').textContent=relative(row.created)}
    anchor=card.nextElementSibling;
  }
  for(const card of existing.values())card.remove();
  $('dictCount').textContent=data.items.length;$('dictStatus').textContent=data.items.length?'':'录音或润色后，可在所有已登录设备查看。';studioControls();
}
async function refreshStudio(){
  if(!studioEnabled||tab!=='studio'||current||$('app').hidden||$('studioSettings').inert)return;
  const seq=++dictEpoch;
  try{const data=await api('dictation');if(seq===dictEpoch&&tab==='studio')studioData(data)}
  catch(e){if(seq===dictEpoch)$('dictStatus').textContent='同步失败 · '+e.message}
}
$('studioProvider').onchange=()=>{dictDirty=true;chooseStyle(dictStyle)};
$('studioSettings').oninput=()=>{dictDirty=true};
$('saveStudio').onclick=run(async()=>{
  const hotkey=$('hotkey').value,selection_hotkey=$('selectionHotkey').value;
  if(hotkey===selection_hotkey)throw Error('录音键与选区润色键不能相同');
  const hotwords=[...new Set($('hotwords').value.split(/[、,，\r\n]+/).map(x=>x.trim()).filter(Boolean))];
  const seq=++dictEpoch;$('studioSettings').inert=true;$('studioStyles').inert=true;$('studioProvider').inert=true;
  try{
    const data=await api('dictation/settings',{...studioChoice(),auto_polish:$('autoPolish').checked,hotkey_enabled:$('hotkeyEnabled').checked,hotkey,selection_hotkey,hotwords,beep:$('dictBeep').checked});
    if(seq!==dictEpoch)return;
    dictDirty=false;studioData(data);toast('已保存语修设置');
  }finally{for(const id of ['studioSettings','studioStyles','studioProvider'])$(id).inert=false}
});
$('studio').onclick=run(()=>home('studio'));
function clearStudio(){
  studioSession++;dictEpoch++;dictDirty=studioBusy=false;dictSettings=null;
  for(const id of ['studioStyles','studioProvider','dictList'])$(id).replaceChildren();
  $('studioSettings').open=false;$('hotwords').value='';studioDraft(null);voiceStatus('prompt','');
}

function theme(){
  const light=localStorage.theme==='light';document.documentElement.classList.toggle('light',light);
  $('theme').replaceChildren(icon(light?'moon':'sun'));document.querySelector('meta[name=theme-color]').content=light?'#FAFAFA':'#09090B';
}
theme();$('theme').onclick=()=>{localStorage.theme=localStorage.theme==='light'?'dark':'light';theme()};
function digits(){
  const input=$('pin');input.value=input.value.replace(/\D/g,'').slice(0,6);
  document.querySelectorAll('#digits span').forEach((n,i)=>{n.classList.toggle('filled',i<input.value.length);n.classList.toggle('cursor',i===input.value.length)});
}
function lock(){
  inbox.reset();
  deleteDialog.close();deleteTarget=null;canDelete=false;listStamp='';commandsEnabled=false;commandCatalog.clear();
  clearStudio();
  relayEpoch++;relayStamp='';transferQueue.length=0;$('relayList').replaceChildren();$('relayText').value='';$('toHost').checked=false;
  closeThread();$('drawer').close();show('app',false);show('lock');items=[];
  for(const id of ['list','thread'])$(id).replaceChildren();for(const id of ['pin','reply','prompt','search'])$(id).value='';digits();$('pin').focus();
}
async function login(code){
  if(authenticating)return;authenticating=true;$('pin').readOnly=true;$('bad').textContent='验证中…';
  try{await api('login',{code});$('pin').value='';digits();$('bad').textContent='输入 6 位解锁码';await start()}
  catch(e){$('bad').textContent=e.message;$('bad').className='error';$('pin').value='';digits();$('digits').classList.remove('shake');void $('digits').offsetWidth;$('digits').classList.add('shake')}
  finally{authenticating=false;$('pin').readOnly=false}
}
$('pin').oninput=()=>{digits();if($('pin').value.length===6)login($('pin').value)};
$('login').onsubmit=e=>{e.preventDefault();if($('pin').value.length===6)login($('pin').value)};
$('logout').onclick=run(async()=>{await inbox.unsubscribeOnLock();await api('logout',{});forget();lock()});
async function monitor(){
  const s=await api('status');const g=s.gpu;

  const capabilities=s.capabilities||[];
  const handoff=capabilities.includes('queue-handoff');
  if(canHandoff!==handoff){canHandoff=handoff;if(current)dock()}
  const background=capabilities.includes('background-jobs');
  if(canBackground!==background){canBackground=background;updateBackgroundJobs([]);if(current)dock()}
  inbox.configure(capabilities.includes('notifications'),capabilities.includes('host-toast'));
  const available=capabilities.includes('commands');
  if(commandsEnabled!==available){commandsEnabled=available;if(!available)closeCommands(true);if(current)dock()}
  updateEngines(Array.isArray(s.engines)?s.engines:[]);
  mediaEnabled=capabilities.includes('media');
  canDelete=capabilities.includes('session-delete');readerDelete();
  studioEnabled=capabilities.includes('polish');show('studio',studioEnabled);
  relayEnabled=capabilities.includes('relay');show('relay',relayEnabled);
  hasVoice=capabilities.includes('transcribe')&&!!navigator.mediaDevices?.getUserMedia&&
    !!(window.AudioContext||window.webkitAudioContext||window.MediaRecorder);
  for(const id of ['replyMic','promptMic','studioTextMic'])show(id,hasVoice);
  hasClipboard=capabilities.includes('clipboard');
  $('hostname').textContent=s.hostname;
  show('studioPush',hasClipboard);show('hostPull',hasClipboard);
  $('toHost').closest('label').hidden=!hasClipboard;
  show('hotkeyOptions',capabilities.includes('hotkey'));
  const stamp=JSON.stringify([g,s.gpu_name,s.cpu,s.ram,s.running,s.max_concurrent,s.memory_warn,catalog.length]);
  if(stamp===metricsStamp&&$('stats').firstElementChild)return;
  metricsStamp=stamp;
  $('stats').replaceChildren(el('i','dot'),...(g?[el('b','gpu',s.gpu_name+' '+g[2]+'°C')]:[]),el('span','',`CPU ${Math.round(s.cpu||0)}%`),el('span',s.memory_warn?'memory-warn':'',`RAM ${Math.round(s.ram||0)}%`),el('b','',`并发 ${s.running} / ${s.max_concurrent??'—'}`),icon('chevron'));
  $('metrics').replaceChildren(...(g?[el('span','',`${s.gpu_name} · 显存 ${(g[0]/1024).toFixed(1)} / ${Math.round(g[1]/1024)} GB`)]:[]),el('span','',`${catalog.length} 个可用引擎`));

  if(s.memory_warn)$('metrics').append(el('span','memory-warn','内存占用较高，建议减少并行任务'));
  $('badge').textContent=s.running;show('badge',s.running>0);
}
function relative(t){
  if(!t)return '';const date=new Date(t*1000),now=new Date(),min=Math.floor((now-date)/60000);
  if(min<1)return '刚刚';if(min<60)return `${min} 分钟前`;
  const hm=date.toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',hour12:false});
  if(date.toDateString()===now.toDateString())return `${Math.floor(min/60)} 小时前`;
  now.setDate(now.getDate()-1);if(date.toDateString()===now.toDateString())return '昨天 '+hm;
  return `${date.getMonth()+1} 月 ${date.getDate()} 日`;
}
function jobInfo(x){return [x.log_incomplete?'部分任务日志未写入':'',x.fork?'分叉':'',x.seconds!=null?`${x.seconds} 秒`:'',x.tokens?`${compact(x.tokens)} tokens`:'',x.usd!=null?`估算 $${Number(x.usd).toFixed(4)}`:''].filter(Boolean).join(' · ')}
function showJobContext(x){$('context').textContent=[engines[engine],labels[x.status],jobInfo(x)].filter(Boolean).join(' · ')}
function setTab(k){tab=k;for(const t of ['sessions','tasks','studio','relay'])$(t).setAttribute('aria-current',String(t===k))}
// A job is a single turn. Navigation and settings belong to the conversation.
let job=null, historyRows=[], turns=[], pageSeq=0, syncSeq=0, indexTimer, listSeq=0;
let canBackground=false,backgroundTasks=[],backgroundStamp='',metricsStamp='';
let jobsRequest,threadSync,historyRequest,lastSync=0;
const stoppedBackground=new Set(),endedJobs=new Set();
const foreground=j=>active(j)&&!endedJobs.has(j.id);
const jobSid=j=>j?.session||j?.resume||'';
const identity=(engine,sid)=>`${engine}:${sid}`;
const sameSession=(x,j)=>x.engine===j.engine && !!x.sid && x.sid===jobSid(j) && !(j.fork&&!j.session);
function closeThread(){
  closeCommands(true);$('dock').style.removeProperty('--keyboard-gap');
  cancelVoice();dropRecording();voiceStatus('reply','');$('lightbox').close();
  version++;pageSeq++;syncSeq++;checking++;listSeq++;
  clearTimeout(indexTimer);stream?.close();stream=null;cursor='';job=null;current=null;
  endedJobs.clear();lastSync=0;updateBackgroundJobs([]);$('backgroundDialog').close();
  historyRows=[];turns=[];historyKey='';before=0;pending='';plan=null;
}
function loadJobs(force=false){
  const rev=version;
  if(!force&&jobsRequest?.rev===rev)return jobsRequest.promise;
  const request={rev};jobsRequest=request;
  request.promise=api('jobs').then(jobs=>{
    if(rev===version&&jobsRequest===request)updateBackgroundJobs(jobs);
    return jobs;
  }).finally(()=>{if(jobsRequest===request)jobsRequest=null});
  return request.promise;
}
function updateBackgroundJobs(jobs){
  backgroundTasks=canBackground&&current?jobs.filter(j=>j.background===true&&!active(j)&&(sameSession(current,j)||j.id===job?.id)):[];
  const entry=$('backgroundJobs'),count=backgroundTasks.length;
  show('backgroundJobs',count>0);
  const title=count?`后台任务 (${count})`:'后台任务';
  if(entry.textContent!==title)entry.textContent=title;
  if(!$('backgroundDialog').open)return;
  const stamp=JSON.stringify(backgroundTasks.map(j=>[j.id,j.title,j.started]));
  if(stamp===backgroundStamp)return;
  backgroundStamp=stamp;
  const list=$('backgroundList'),focusId=document.activeElement?.dataset.backgroundId;
  list.replaceChildren(...backgroundTasks.map(j=>{
    const row=el('div','bar'),title=j.title||'此前的任务';
    const stop=button('停止后台',async()=>{
      if(!canBackground||stoppedBackground.has(j.id)||!backgroundTasks.some(x=>x.id===j.id))return;
      if(!confirm(`停止「${title.slice(0,100)}」的后台进程？`))return;
      const rev=version;
      stoppedBackground.add(j.id);stop.disabled=true;
      try{
        await api('stop',{id:j.id,background:true});
        if(rev===version){
          updateBackgroundJobs(backgroundTasks.filter(x=>x.id!==j.id));
          run(()=>loadJobs(true))();
        }
      }finally{
        stoppedBackground.delete(j.id);
        for(const b of list.querySelectorAll('.stop-background'))if(b.dataset.backgroundId===j.id)b.disabled=false;
      }
    },'stop-background');
    stop.dataset.backgroundId=j.id;stop.disabled=stoppedBackground.has(j.id);
    stop.setAttribute('aria-label',`停止后台 · ${title}`);
    row.append(el('span','grow',title),stop);return row;
  }));
  show('backgroundEmpty',!count);
  if(focusId)([...list.querySelectorAll('button')].find(b=>b.dataset.backgroundId===focusId&&!b.disabled)||$('backgroundClose')).focus();
}
$('backgroundJobs').onclick=()=>{
  if(!backgroundTasks.length||$('backgroundDialog').open)return;
  $('backgroundDialog').showModal();backgroundStamp='';updateBackgroundJobs(backgroundTasks);
  run(loadJobs)();
};
$('backgroundClose').onclick=()=>$('backgroundDialog').close();
$('backgroundDialog').addEventListener('close',()=>{
  if(current&&desktopShortcut.matches&&$('backgroundJobs').hidden&&!$('composer').hidden&&!$('reply').readOnly)$('reply').focus({preventScroll:true});
});
function remember(jobId=job?.id){
  const record={key:current?.key||'',sid:current?.sid||'',engine:current?.engine||engine,jobId:jobId||'',tab};
  localStorage.lastSession=JSON.stringify(record);
  localStorage.removeItem('lastJob');
}
function forget(){localStorage.removeItem('lastSession');localStorage.removeItem('lastJob')}
function groupJobs(jobs,sessions){
  const index=new Map(sessions.map(x=>[identity(x.engine,x.sid),x]));
  const groups=new Map();
  for(const j of [...jobs].sort((a,b)=>b.started-a.started)){
    const key=identity(j.engine,jobSid(j)||j.id);
    if(!groups.has(key))groups.set(key,{...j,title:j.displayTitle||index.get(key)?.title||j.title,rounds:0});
    groups.get(key).rounds+=1+(j.injected||0);
  }
  return [...groups.values()];
}
async function home(k,restore=false){
  const returning=!!current;relayEpoch++;
  closeThread();forget();setTab(k);show('reader',false);show('home');show('filters',k==='sessions');show('empty',k==='sessions');
  const listing=k==='sessions'||k==='tasks';show('studioPanel',k==='studio');show('relayPanel',k==='relay');show('info',listing);show('list',listing);
  $('title').textContent=({studio:'语修工坊',relay:'跨设备中转',sessions:'会话',tasks:'任务'})[k];$('thread').replaceChildren();$('list').replaceChildren();$('count').textContent='';$('info').textContent='加载中…';
  if(!restore)limit=40;
  const rev=version;await refresh();if(rev!==version)return;
  scrollTo(0,restore?oldY:0);
  enter($('home').querySelector('main'),returning?'translateX(-22px)':'translateY(7px)',returning?240:190);
}
async function refresh(){
  if(tab==='studio')return refreshStudio();
  if(tab==='relay')return refreshRelay();
  const seq=++listSeq,isHistory=tab==='sessions';
  const [data,jobs]=await Promise.all([api('sessions'+(allEmpty?'?empty=1':'')),isHistory?null:api('jobs')]);
  if(seq!==listSeq||current)return;
  items=isHistory?data.items:groupJobs(jobs,data.items);ready=data.ready!==false;
  if(!ready)setTimeout(()=>{if(seq===listSeq&&!current)run(refresh)()},2000);
  $('info').textContent=!ready?'正在整理本机记录…':data.errors?`${data.errors} 个文件暂时无法读取`:'';
  $('empty').textContent=allEmpty?'隐藏空会话':`显示空会话 (${data.hidden||0})`;render();
}

const deleteDialog=$('deleteDialog');
let canDelete=false,deleteTarget=null,deleting=false;
function blockedReason(x){
  if(x.indexOnly)return '此项仅剩索引记录，无可移出的本机日志';
  if(x.deleteBlocked)return x.deleteBlocked;
  if(x.unknown)return '无法确认桌面会话状态，请刷新后再试';
  if(x.occupied||x.recent||['active','busy','running'].includes(x.state))return '会话正在使用或最近有写入，请稍后再试';
  if(current?.key===x.key&&(sending||voice||active(job)||stream||job?.pending?.length))return '会话正在处理任务，请稍后再试';
  return '';
}
function deleteButton(b,x){
  const reason=blockedReason(x);
  b.setAttribute('aria-disabled',String(!!reason));b.title=reason||'删除会话';
  b.setAttribute('aria-label',reason?`暂不可删除：${reason}`:`删除会话：${x.title||'未命名会话'}`);
  b.onclick=e=>{
    e.stopPropagation();
    if(!canDelete||deleting||deleteDialog.open)return;
    const row=current||x;
    if(row.key!==x.key)return;
    const blocked=blockedReason(row);if(blocked)return toast(blocked);
    clearTimeout(noticeTimer);show('notice',false);deleteTarget=row;
    $('deleteSubject').textContent=row.title||'未命名会话';
    $('deleteEngine').replaceChildren(emblem(row.engine),engines[row.engine]);
    $('deleteDir').textContent=row.cwd||row.workdir||'目录未知';
    $('deleteError').textContent='';deleteDialog.showModal();
  };
}
function readerDelete(){
  const visible=canDelete&&!!current?.key&&current.key===historyKey;
  show('readerDelete',visible);
  if(visible)deleteButton($('readerDelete'),current);
}
function cancelDelete(){if(!deleting)dismiss(deleteDialog)}
$('deleteCancel').onclick=cancelDelete;
deleteDialog.oncancel=e=>{e.preventDefault();cancelDelete()};
deleteDialog.onclick=e=>{if(e.target===deleteDialog)cancelDelete()};
deleteDialog.onclose=()=>{deleteDialog.classList.remove('leaving');deleteTarget=null};
$('deleteConfirm').onclick=run(async()=>{
  if(!canDelete||deleting||!deleteTarget||deleteDialog.classList.contains('leaving'))return;
  const x=deleteTarget,rev=version,button=$('deleteConfirm');
  const reason=blockedReason(current||x);
  if(reason||current&&current.key!==x.key){$('deleteError').textContent=reason||'会话已变化，请重新确认';return}
  deleting=button.disabled=$('deleteCancel').disabled=true;
  button.textContent='归档中…';$('deleteError').textContent='';
  try{
    const result=await api('sessions/delete',{key:x.key});
    if(rev!==version)return;
    if(!result.ok||result.key!==x.key)throw Error('未确认归档结果，请刷新会话列表');
    dismiss(deleteDialog);
    if(current){
      await home('sessions');
    }else{
      listSeq++;
      const card=[...$('list').children].find(n=>n.dataset.key===x.key);
      if(card?.animate&&!reduced.matches){
        const fade=card.animate([{opacity:1,transform:'none'},{opacity:0,transform:'translateY(-5px) scale(.985)'}],{duration:155,easing:'ease-in',fill:'forwards'});
        await fade.finished.catch(()=>{});
      }
      if(rev!==version)return;
      items=items.filter(v=>v.key!==x.key);render();
    }
    toast('已删除并安全归档');
  }catch(e){
    if(deleteDialog.open)$('deleteError').textContent=e.message;else toast(e.message);
  }finally{
    deleting=button.disabled=$('deleteCancel').disabled=false;button.textContent='确认删除';
  }
});

let listStamp='';
function render(){
  const list=$('list'),q=$('search').value.trim().toLowerCase();
  show('clear',!!q);
  const filtered=items.filter(x=>tab==='tasks'||(catalog.some(c=>c.id===x.engine)&&(!filter||filter===x.engine||(filter==='active'&&(x.kind||x.recent)))&&[x.title,x.cwd,x.sid].join(' ').toLowerCase().includes(q)));
  $('count').textContent=filtered.length;
  document.querySelectorAll('#chips button').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.filter===filter)));
  const visible=filtered.slice(0,limit);
  if(tab==='sessions'){
    const stamp=JSON.stringify([engineSignature,canDelete,ready,filter,filtered.length,Math.floor(Date.now()/60000),visible]);
    if(list.childElementCount&&stamp===listStamp)return;
    listStamp=stamp;
  }else listStamp='';
  const previous=new Set([...list.children].map(n=>n.dataset.key));list.replaceChildren();
  if(!filtered.length&&ready){
    const selected=catalog.find(x=>x.id===filter);
    const empty=!catalog.length?'尚未发现可用的 Agent CLI。安装后刷新页面。':selected?.has_sessions&&!selected.can_dispatch&&!items.some(x=>x.engine===filter)?'检测到本机历史，暂未接入该引擎的阅读器':'没有匹配会话';
    list.append(el('p','step',tab==='sessions'?empty:'还没有派发任务'));
  }
  for(const x of visible){
    const entry=button('',async()=>{oldY=scrollY;if(x.sessionArchived)return toast('会话已安全归档');if(x.indexOnly)return toast('只有索引，没有本机日志');if(x.key)await read(x);else await openJob(x)},'entry '+x.engine);
    entry.dataset.key=x.key||x.id;entry.dataset.engine=x.engine;
    const head=el('div','bar');head.append(emblem(x.engine),el('span','who',engines[x.engine]));
    const state=x.sessionArchived?'会话已归档':x.kind?[x.kind,x.state].filter(Boolean).join(' · '):x.recent?'最近活跃':labels[x.status];
    if(state){
      const halted=['failed','stopped','interrupted'].includes(x.status);
      const n=el('span',x.kind||active(x)||x.recent||halted?'live':'',state);
      if(n.className)n.prepend(el('i',halted?'dot halted':x.state==='idle'?'dot':'dot pulse'));
      head.append(n);
    }
    head.append(el('time','',relative(x.time||x.started)));
    const foot=el('div','bar meta');foot.append(icon('folder'),el('span','grow',baseName(x.cwd||x.workdir)));
    if(x.key)foot.append(el('span','',x.count+' 条消息'),el('span','',compact(x.tokens)+' tokens'));
    else foot.append(el('span','',`共 ${x.rounds} 轮`),el('span','',x.seconds!=null?`${x.seconds} 秒`:labels[x.status]));
    entry.append(head,el('div','name',x.title||'未命名会话'),foot);
    let card=entry;
    if(canDelete&&x.key&&tab==='sessions'){
      card=el('div','session-card');card.dataset.key=x.key;
      const remove=el('button','delete-session');remove.append(icon('trash'));deleteButton(remove,x);
      card.append(entry,remove);
    }
    list.append(card);
    if(!previous.has(entry.dataset.key)&&list.childElementCount<=8)enter(card);
  }
  if(filtered.length>limit){const b=button('加载更多',()=>{limit+=40;render()});b.id='more';list.append(b)}
}
function updateEngines(data){
  const signature=JSON.stringify(data);if(signature===engineSignature)return;
  engineSignature=signature;
  catalog=data.filter(x=>x&&Object.hasOwn(engines,x.id)&&x.installed);
  runners=catalog.filter(x=>x.installed&&x.can_dispatch).map(x=>x.id);
  if(filter!=='active'&&!catalog.some(x=>x.id===filter))filter='';
  $('chips').replaceChildren();$('runners').replaceChildren();
  for(const x of catalog)if(x.short)engines[x.id]=x.short;
  for(const [key,title] of [['','全部'],...catalog.map(x=>[x.id,engines[x.id]]),['active','活跃中']]){
    const b=button(title,()=>{filter=key;limit=40;render();b.scrollIntoView({block:'nearest',inline:'nearest'})});
    b.dataset.filter=key;b.setAttribute('aria-pressed',String(key===filter));$('chips').append(b);
  }
  for(const k of runners){
    const b=button(engines[k],()=>{pickEngine(k);invalidate()});b.dataset.engine=k;b.className=k;
    b.setAttribute('aria-pressed',String(k===engine));b.prepend(emblem(k));$('runners').append(b);
  }
  show('new',!!runners.length);show('studioTask',!!runners.length);
  if($('drawer').open&&!runners.includes(engine)){
    invalidate();$('sendError').textContent='此引擎已不可用，请重新选择';
  }
  if(current)dock();
}
$('sessions').onclick=run(()=>home('sessions'));$('tasks').onclick=run(()=>home('tasks'));
$('empty').onclick=run(()=>{allEmpty=!allEmpty;return refresh()});$('refresh').onclick=run(refresh);
$('search').oninput=()=>{limit=40;render()};$('clear').onclick=()=>{$('search').value='';render();$('search').focus()};
$('back').onclick=run(()=>home(tab,true));

function nearBottom(){return scrollY+innerHeight>document.documentElement.scrollHeight-120}
function bottom(){scrollTo(0,document.documentElement.scrollHeight);show('jump',false)}
$('jump').onclick=bottom;window.addEventListener('scroll',()=>show('jump',!!current&&!nearBottom()),{passive:true});
new ResizeObserver(()=>{if(current)document.documentElement.style.setProperty('--dock',$('dock').offsetHeight+'px')}).observe($('dock'));
function mediaPaths(text){
  const found=new Map();
  const base=(projects[0]||'').replaceAll('\\','/').replace(/\/$/,'')+'/';
  const root=base.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');
  const pattern=new RegExp('(?:'+root+'|\\./)'+/[^<>"`|?*:\x00-\x1f]*?\.(?:png|jpe?g|webp|gif|mp4|webm|mov)(?=$|[\s`'"，。！？；、：）】》」』”’\])}>,;!?#:*]|\.(?![a-z0-9]))/.source,'gi');
  for(const match of text.replaceAll('\\','/').matchAll(pattern)){
    let path=match[0].startsWith('./')?base+match[0].slice(2):match[0];
    try{path=decodeURIComponent(path)}catch{}
    path=path.replaceAll('\\','/');
    const parts=path.slice(base.length).split('/');
    if(path.length>500||parts.some(p=>!p||p.startsWith('.')||/[~:\x00-\x1f]/.test(p)))continue;
    const key=path.toLowerCase();
    if(!found.has(key))found.set(key,{name:parts.at(-1),path:parts.join('/'),video:/\.(mp4|webm|mov)$/i.test(path),src:'/api/media?path='+encodeURIComponent(path)});
  }
  return [...found.values()];
}
let slides=[],slide=0;
function downloadLink(link,item){
  link.href=item.download||item.src+'&download=1';link.download=item.name;link.setAttribute('aria-label','下载 '+item.name);
}
function showSlide(index){
  slide=(index+slides.length)%slides.length;const item=slides[slide];
  $('lightImage').src=item.src;$('lightImage').alt=item.name;
  $('lightCount').textContent=`${slide+1} / ${slides.length}`;
  $('lightName').textContent=item.name;$('lightPath').textContent=item.path;
  downloadLink($('lightDownload'),item);show('lightPrev',slides.length>1);show('lightNext',slides.length>1);
}
function openImage(items,item){
  slides=items.filter(x=>!x.video&&!x.failed);showSlide(slides.indexOf(item));$('lightbox').showModal();
}
$('lightPrev').onclick=()=>showSlide(slide-1);$('lightNext').onclick=()=>showSlide(slide+1);
$('lightClose').onclick=()=>dismiss($('lightbox'));
$('lightbox').onclose=()=>{slides=[];$('lightImage').removeAttribute('src');$('lightDownload').removeAttribute('href')};
$('lightbox').onclick=e=>{if(e.target===$('lightbox')||e.target===$('lightStage'))dismiss($('lightbox'))};
$('lightbox').onkeydown=e=>{
  if(e.key==='ArrowRight')showSlide(slide+1);
  if(e.key==='ArrowLeft')showSlide(slide-1);
};
let swipeStart;
$('lightStage').addEventListener('touchstart',e=>{swipeStart=e.touches.length===1?e.touches[0].clientX:null},{passive:true});
$('lightStage').addEventListener('touchend',e=>{
  if(swipeStart==null||!slides.length)return;
  const dx=e.changedTouches[0].clientX-swipeStart;swipeStart=null;
  if(Math.abs(dx)>60)showSlide(slide+(dx<0?1:-1));
},{passive:true});
function gallery(article,text){
  if(!mediaEnabled||!text||!article)return;
  const items=mediaPaths(text);if(!items.length)return;
  let grid=article.querySelector('.gallery');
  if(!grid){grid=el('div','gallery');article.append(grid)}
  if(grid.childElementCount===items.length)return;
  grid.replaceChildren();
  for(const item of items){
    const card=el('figure',item.video?'preview movie':'preview');
    const asset=el(item.video?'video':'img');
    if(item.video){
      asset.controls=true;asset.playsInline=true;asset.preload='metadata';card.append(asset);
    }else{
      const zoom=button('',()=>openImage(items,item),'thumb');zoom.setAttribute('aria-label','查看大图 '+item.name);
      asset.alt=item.name;asset.loading='lazy';asset.decoding='async';zoom.append(asset);card.append(zoom);
    }
    const caption=el('figcaption','bar'),link=el('a','media-download');
    downloadLink(link,item);link.append(icon('download'));caption.append(el('span','grow',item.name),link);
    card.append(caption);grid.append(card);
    asset.onerror=()=>{item.failed=true;card.replaceChildren(el('span','unavailable',item.name+' · 暂不可预览'))};
    asset.src=item.src;
  }
}
function markdown(n,html){
  // markdown-it emits inline alignment on table cells. Keep the CSP strict.
  n.innerHTML=html.replace(/<(td|th) style="text-align:(left|center|right)">/g,'<$1 class="align-$2">');
  n.querySelectorAll('pre').forEach(pre=>{
    const wrap=el('div','codebox'),bar=el('div','bar'),lang=pre.querySelector('code')?.className.replace('language-','')||'代码';
    const b=button('复制',async()=>{
      if(navigator.clipboard)await navigator.clipboard.writeText(pre.textContent);
      else{const r=document.createRange();r.selectNodeContents(pre);getSelection().removeAllRanges();getSelection().addRange(r);if(!document.execCommand('copy'))throw Error('请长按复制')}
      b.replaceChildren(icon('check'),'已复制');b.classList.add('copied');setTimeout(()=>{b.replaceChildren(icon('copy'),'复制');b.classList.remove('copied')},1600);
    },'copy');b.prepend(icon('copy'));bar.append(el('span','grow',lang),b);pre.before(wrap);wrap.append(bar,pre);
  });
}
function block(r,key){
  const tool=r.role==='tool',fold=tool||r.fold;
  if(r.role==='system'&&!fold)return el('div','system',r.text);
  const n=el(fold?'details':'article',r.role),v=el('div',(fold?'body ':'')+(r.html?'md':'plain'));
  if(fold){const summary=el('summary');summary.append(el('span','',tool?`${r.name||'工具'}　${r.text.slice(0,65)}`:`${r.name} · 点击展开`),icon('chevron'));if(!tool)summary.prepend(icon('note'));n.append(summary)}
  if(r.role==='assistant'){const title=el('div','bar agent');title.append(emblem(engine),engines[engine]);n.append(title)}
  if(r.html)markdown(v,r.html);else v.textContent=r.text;n.append(v);
  let original=r.text||'';
  if(r.role==='assistant')gallery(n,original);
  if(r.more){let ref=r.more;const b=button('展开更多内容',async()=>{
    b.disabled=true;try{const d=await api(`history?key=${key}&ref=${ref}`);v.append(document.createTextNode(d.text));if(r.role==='assistant'){original+=d.text;gallery(n,original)}ref=d.more;if(!ref)b.remove()}finally{b.disabled=false}
  });n.append(b);if(tool)n.addEventListener('toggle',()=>{if(n.open&&ref===r.more)b.click()},{once:true})}
  return n;
}
function tools(rows,key){
  const n=el('details','tools'),s=el('summary'),label=el('span'),steps=el('div','steps');s.append(icon('gear'),label,icon('chevron'));n.append(s,steps);
  let data=rows;
  function paint(){
    const names=[...new Set(data.map(v=>v.name).filter(v=>v&&v!=='返回结果'))];
    label.textContent=`执行了 ${data.length} 项工具操作`+(names.length?' · '+names.slice(0,3).join(' · '):'');
    if(n.open)steps.replaceChildren(...data.map(r=>block(r,key)));
  }
  n.extend=(extra,first=false)=>{data=first?[...extra,...data]:[...data,...extra];paint()};
  n.ontoggle=()=>{if(n.open&&!steps.childElementCount)paint()};paint();return n;
}
const rowKeys=new WeakMap(),rowNodes=new WeakMap();
function rowKey(row){
  if(!rowKeys.has(row))rowKeys.set(row,JSON.stringify(row));
  return rowKeys.get(row);
}
function mergePage(previous,incoming){
  if(!previous.length||!incoming.length)return incoming.length?incoming:previous;
  const keys=previous.map(rowKey),fresh=incoming.map(rowKey);
  let offset=-1,count=0;
  for(let i=0;i<keys.length;i++){
    if(keys[i]!==fresh[0])continue;
    let matched=1;
    while(matched<fresh.length&&keys[i+matched]===fresh[matched])matched++;
    if(matched>=count){offset=i;count=matched}
    if(matched===fresh.length||i+matched===keys.length)break;
  }
  if(offset<0)return incoming;
  if(count===fresh.length)return previous;
  return [...previous.slice(0,offset+count),...incoming.slice(count)];
}
function matchesPrompt(row,j,prompt){
  if(row.role!=='user')return false;
  const stamp=typeof row.time==='number'?row.time*1000:Date.parse(row.time);
  if(stamp && j.started && stamp<j.started*1000-2500)return false;
  const text=row.text.trim();
  return text===prompt||!!(j.title&&text.startsWith(j.title.trim())&&j.title.trim().length>=Math.min(text.length,95));
}
function historyPrompt(j,prompt,floor=-1,prior=0){
  let best=-1,distance=Infinity;
  for(let i=0;i<historyRows.length;i++){
    const row=historyRows[i];
    if(!matchesPrompt(row,j,prompt))continue;
    if(prior>0){prior--;continue}
    if(i<=floor)continue;
    const stamp=typeof row.time==='number'?row.time*1000:Date.parse(row.time);
    const delta=Math.abs(stamp-j.started*1000)||0;
    if(delta<distance){best=i;distance=delta}
  }
  return best;
}
function renderRow(r){
  if(!rowNodes.has(r))rowNodes.set(r,r.role==='tools'?tools(r.steps,historyKey):block(r,historyKey));
  return rowNodes.get(r);
}
function renderTurn(t,floor){
  const idx=historyPrompt(t.job,t.prompt,floor,t.prior);
  const matched=idx>=0;
  let persisted='',toolsLeft=0,end=idx;
  t.persistedUsers=[];
  if(matched){
    for(let i=idx+1;i<historyRows.length;i++){
      const r=historyRows[i];
      if(r.role==='user'){
        if(t.persistedUsers.length>=(t.job.injected||t.events.filter(e=>e.mode==='inject').length))break;
        t.persistedUsers.push(r.text.trim());end=i;continue;
      }
      end=i;
      if(r.role==='assistant')persisted+=r.text;
      if(r.role==='tools')toolsLeft+=r.steps.filter(v=>v.name!=='返回结果').length;
    }
  }
  t.renderedRows=historyRows;t.floor=floor;t.nextFloor=matched?end:floor;t.after=end;t.dirty=false;
  t.node.replaceChildren();t.live=null;t.skip=persisted;t.toolsLeft=toolsLeft;
  if(!matched)t.node.append(block({role:'user',text:t.prompt}));
  if(t.job.log_incomplete&&t.job.id!==job?.id)t.node.append(el('p','step',jobInfo(t.job)));
  const output=t.events.filter(e=>e.type==='text').map(e=>e.text).join('');
  const covered=t.trimmed?persisted.slice(t.discarded||0):persisted;
  const overlap=!t.trimmed||!!covered&&(output.startsWith(covered)||covered.startsWith(output));
  t.synced=matched&&t.done&&!!persisted&&!!output&&!!overlap&&covered.startsWith(output);
  if(t.trimmed){
    t.skip=overlap?covered:'';t.toolsLeft=0;
    if(!t.synced&&persisted.length<(t.discarded||0))tailNotice(t);
  }
  for(const e of t.events){
    if(e.type==='user'&&e.action==='started')continue;
    if(!t.synced||e.type==='error'||e.type==='user')paintEvent(t,e);
  }
}
function renderHistory(){
  const thread=$('thread'),entries=historyRows.map(renderRow),after=new Map(),tail=[];
  let floor=-1;
  for(const t of turns){
    if(t.renderedRows!==historyRows||t.floor!==floor||t.dirty)renderTurn(t,floor);
    floor=t.nextFloor;
    if(t.after<0)tail.push(t.node);
    else{
      if(!after.has(t.after))after.set(t.after,[]);
      after.get(t.after).push(t.node);
    }
  }
  const nodes=entries.flatMap((n,i)=>[n,...(after.get(i)||[])]).concat(tail,[...thread.querySelectorAll(':scope > .command-card')]);
  if(!nodes.length)nodes.push(thread.querySelector(':scope > .empty-thread')||el('p','step empty-thread',before?'本段只有系统事件，请加载更早记录':'暂无对话'));
  const expected=new Set(nodes);
  // Removing stale nodes first keeps existing selections and expanded rows attached.
  for(const n of [...thread.children])if(!expected.has(n))n.remove();
  let anchor=thread.firstChild;
  for(const n of nodes){
    if(n!==anchor)thread.insertBefore(n,anchor);
    anchor=n.nextSibling;
  }
}
function page(older=false){
  if(!historyKey)return;
  const rev=version,key=historyKey,existing=historyRequest;
  if(existing?.rev===rev&&existing.key===key){
    if(older===existing.older)return existing.promise;
    return existing.promise.catch(()=>{}).then(()=>{if(version===rev&&historyKey===key&&(!older||before))return page(older)});
  }
  const request={rev,key,older};historyRequest=request;
  request.promise=loadPage(older).finally(()=>{if(historyRequest===request)historyRequest=null});
  return request.promise;
}
async function loadPage(older){
  const seq=++pageSeq,key=historyKey,rev=version;
  $('earlier').disabled=true;
  try{
    const d=await api(`history?timeline=1&key=${encodeURIComponent(key)}`+(older?`&before=${before}`:''));
    if(seq!==pageSeq||rev!==version||key!==historyKey)return;
    const priorRows=historyRows,y=scrollY,height=document.documentElement.scrollHeight,follow=nearBottom()||!historyRows.length;
    if(older){
      if(d.rows.at(-1)?.role==='tools'&&historyRows[0]?.role==='tools'){
        historyRows=[{...historyRows[0],steps:[...d.rows.pop().steps,...historyRows[0].steps]},...historyRows.slice(1)];
      }
      historyRows=[...d.rows,...historyRows];before=d.before;
    }else if(d.rows.length){
      const next=mergePage(historyRows,d.rows);
      if(next===d.rows||rowKey(historyRows[0])===rowKey(d.rows[0]))before=d.before;
      historyRows=next;
    }else if(!historyRows.length)before=d.before;
    show('earlier',!!before);
    if(priorRows===historyRows&&$('thread').childElementCount&&!turns.some(t=>t.dirty))return;
    renderHistory();
    if(older)scrollTo(0,y+document.documentElement.scrollHeight-height);
    else if(follow){
      const position=scrollY;
      requestAnimationFrame(()=>{if(rev===version&&scrollY===position)bottom()});
    }
  }finally{if(seq===pageSeq)$('earlier').disabled=false}
}
function view(x){
  closeThread();current={...x};historyKey=x.key||'';
  show('home',false);show('reader');show('earlier',false);show('quick',false);$('reply').value='';grow();$('thread').replaceChildren();
  $('avatar').replaceChildren(emblem(x.engine));$('subject').textContent=x.title||'未命名会话';
  $('context').textContent=[engines[x.engine],baseName(x.workdir||x.cwd),x.state].filter(Boolean).join(' · ');
  $('reader').className=x.engine;configure(x);dock();scrollTo(0,0);
  enter($('reader').querySelector('main'),'translateX(24px)',240);
}
async function read(x){
  view(x);remember();const rev=version;
  const jobs=await loadJobs().catch(()=>{toast('任务状态暂不可用，先显示历史');return []});
  if(rev===version)await restoreTurns(jobs);
}
async function openJob(x){
  const rev=++version;
  const [sessions,jobs]=await Promise.all([api('sessions'),api('jobs')]);if(rev!==version)return;
  await openSaved({engine:x.engine,sid:jobSid(x),jobId:x.id},sessions.items,jobs);
}
async function openSaved(saved,sessions,jobs){
  const j=jobs.find(v=>v.id===saved.jobId);
  const eng=j?.engine||saved.engine,sid=j?.session||saved.sid||j?.resume;
  const session=sessions.find(v=>v.engine===eng&&(sid?v.sid===sid:v.key===saved.key));
  if(j?.sessionArchived)return home('sessions');
  if(!session&&!j)return home(tab);
  view(session||{engine:eng,sid,title:j.displayTitle||j.title,cwd:j.cwd,workdir:j.cwd,commandSettings:j.commandSettings});
  remember(j?.id);await restoreTurns(jobs,j);
}
async function restoreTurns(jobs,selected){
  const rev=version;
  const related=jobs.filter(j=>sameSession(current,j)||j.id===selected?.id).sort((a,b)=>a.started-b.started);
  const running=related.find(foreground),latest=running||related.at(-1);
  job=latest||null;updateBackgroundJobs(jobs);
  if(latest?.log_incomplete)showJobContext(latest);
  if(engine==='codex'&&job?.sandbox==='read-only'&&!current.commandSettings?.sandbox)$('sandbox').value='read-only';
  dock();remember();
  if(historyKey)await page();if(rev!==version)return;
  // The index can lag a new session. Replay its completed turns in order, never in place of history.
  let floor=-1;
  for(const j of related){
    if(foreground(j))continue;
    if(historyKey){
      const idx=historyPrompt(j,j.title,floor);
      if(idx>=0)floor=idx;
      if(idx<0&&j.started<=current.time)continue;
      if(idx>=0&&!(canBackground&&j.background)&&historyRows.slice(idx+1).find(r=>r.role==='assistant'||r.role==='user')?.role==='assistant')continue;
    }
    const t=addTurn(j,j.title,false);
    try{
      const res=await fetch('/api/events?id='+encodeURIComponent(j.id));
      if(!res.ok)throw Error('回放不可用');
      await replay(t,res,rev);if(rev!==version)return;
    }catch{if(rev!==version)return;retain(t,{type:'error',text:'回放暂不可用，请刷新'})}
    t.done=true;t.retries=0;t.dirty=true;
  }
  if(running)watch(running,running.title,false);
  else if(turns.length)renderHistory();
  for(const t of turns)if(t.done)formatTurn(t);
  if(!running&&latest&&(!historyKey||turns.length))scheduleIndex();
  if(!running)for(const item of latest?.held||[]){
    if(!turns.some(t=>t.events.some(e=>e.queue_id===item.queue_id))){
      const note=el('div','step',`未发送 · ${item.text}（${item.reason}）`);$('thread').append(note);
    }
  }
  requestAnimationFrame(bottom);
}
$('earlier').onclick=run(()=>page(true));
$('latest').onclick=run(async()=>{const rev=version;await syncThread(undefined,true);if(rev===version&&current)bottom()});

function desktopCommand(x){
  const id=x?.session||x?.sid||x?.resume;
  if(typeof id!=='string'||!/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(id))return '';
  const prefix={claude:'claude --resume',codex:'codex resume',antigravity:'agy --resume'}[x.engine];
  return typeof prefix==='string'?`${prefix} ${id}`:'';
}
$('desktop').onclick=run(async()=>{
  const command=desktopCommand(current);if(!command)return;
  const dir=current.cwd||current.workdir;
  try{await navigator.clipboard.writeText(command)}
  catch{window.prompt('请长按复制电脑端续接命令',command);return}
  const hint=dir&&dir!==projects[0]?` · 请在 ${dir} 运行`:'';
  toast('已复制桌面续接命令'+hint);
});
const midLabels={inject:'中途插话',queue:'轮后排队',interrupt:'打断改派'};
let midMode='inject',midTarget='',midRequest=null,canHandoff=false;
function describeQueue(){
  const count=turns.find(t=>t.job.id===job?.id)?.events.filter(e=>e.type==='user'&&(e.action||e.mode)==='queue').length||0;
  const waiting=canHandoff&&foreground(job)&&count>0;
  const label=waiting?'停止并接力':'停止',status=waiting?`${count} 条待发`:'';
  if($('stop').textContent!==label)$('stop').textContent=label;
  show('queueState',waiting);
  if($('queueState').textContent!==status)$('queueState').textContent=status;
}
function midModes(){return catalog.find(x=>x.id===engine)?.can_inject?['inject','queue','interrupt']:['queue','interrupt']}
function updateMode(){
  if($('midMode').textContent!==midLabels[midMode])$('midMode').replaceChildren(midLabels[midMode],icon('chevron'));
  $('midMode').classList.toggle('interrupt',midMode==='interrupt');
  $('reply').placeholder={inject:'补充一句…',queue:canHandoff?'本轮完成或停止后发送…':'本轮成功后继续…',interrupt:'停止当前任务，改为…'}[midMode];
  updateSendHint();
}
$('midMode').onclick=()=>{
  const choices=midModes();midMode=choices[(choices.indexOf(midMode)+1)%choices.length];midRequest=null;updateMode();
};
function markMessage(n,e){
  const meta=n.querySelector('.mid-caption');meta.replaceChildren();
  const state=e.action||e.mode;
  const labels={inject:'插话',queue:'排队中',interrupt:'已打断改派',started:'已接力',cancelled:'已取消',held:'未发送'};
  meta.append(labels[state]||'');
  if(state==='held')meta.append(' · '+(e.reason||'请检查后重新发送'));
  if(state!=='queue')return;
  const cancel=button('取消',async()=>{
    cancel.disabled=true;
    try{
      await api('jobs/cancel-queued',{id:e.id||e.receipt?.id||job.id,queue_id:e.queue_id});
      e.action='cancelled';markMessage(n,e);describeQueue();
    }catch(err){toast(err.message);cancel.disabled=false}
  },'cancel-queued');
  meta.append(' · ',cancel);
}
function paintMessage(t,e){
  t.live=null;
  if(e.mode==='inject'&&t.persistedUsers?.length&&t.persistedUsers[0]===e.text.trim()){
    t.persistedUsers.shift();return;
  }
  const n=block({role:'user',text:e.text});n.classList.add('mid-message');n.dataset.queueId=e.queue_id;
  n.append(el('div','mid-caption'));markMessage(n,e);t.node.append(n);enter(n);
}
function midEvent(t,e){
  const key=e.queue_id||e.request;
  if(!key)return;
  const existing=turns.flatMap(x=>x.events).find(x=>x.type==='user'&&x.queue_id===key);
  if(e.type==='user'){
    if(existing)return;
    e.queue_id=key;t.events.push(e);paintMessage(t,e);
  }else if(existing){
    existing.action=e.action;existing.reason=e.reason;
    const node=[...$('thread').querySelectorAll('.mid-message')].find(n=>n.dataset.queueId===key);
    if(node)markMessage(node,existing);
  }
  describeQueue();
}
async function sendDuring(text){
  const t=turns.at(-1),target=job?.id,rev=version;
  if(!target||t?.job.id!==target){toast('正在接入会话，请稍后再试');return}
  if(!midRequest||midRequest.text!==text||midRequest.id!==target||midRequest.mode!==midMode){
    midRequest={id:target,text,mode:midMode,request:crypto.randomUUID().replaceAll('-','')};
  }
  const data=midRequest;
  busy(true);$('midMode').disabled=true;
  try{
    const receipt=await api('jobs/message',data);
    if(rev!==version)return;
    if(turns.includes(t))midEvent(t,{type:'user',...data,...receipt});
    midRequest=null;voiceStatus('reply','');$('reply').value='';show('quick',false);
    if(data.mode==='inject'&&receipt.mode==='queue')toast('本轮正在收尾，已转为轮后排队');
    if(!stream)await syncThread();
    requestAnimationFrame(bottom);
  }catch(e){if(rev===version)toast(e.message)}
  finally{$('midMode').disabled=false;busy(false)}
}

function resumableEngine(){return catalog.some(c=>c.id===current?.engine&&c.can_resume&&c.can_dispatch)}
function canReply(){return !!current?.sid&&resumableEngine()&&current.resumable!==false}
function localOnly(){return commandsEnabled&&!!current&&((foreground(job)||stream)?!resumableEngine():!canReply())}
function dock(){
  const x=current;if(!x)return;
  readerDelete();show('desktop',!!desktopCommand(x));
  const running=foreground(job)||!!stream,can=canReply();
  show('midMode',resumableEngine());show('running',running);
  show('composer',running&&resumableEngine()||can||localOnly()&&!!(x.key||job));
  show('readonly',!running&&!can);show('settings',!running&&can);
  $('composer').classList.toggle('command-only',localOnly());
  $('readonly').textContent=x.resumeBlocked||(!x.sid||x.resumable===false?'此记录没有可续接的会话 ID':'当前主机未启用此引擎派单，仅可阅读');
  if(!running&&!can&&x.engine==='dsh'&&x.parentSession){
    $('readonly').append(button('打开主会话',async()=>{
      const rev=version,data=await api('sessions?empty=1');if(rev!==version)return;
      const parent=data.items.find(r=>r.engine==='dsh'&&r.sid===x.parentSession&&!r.indexOnly);
      if(!parent)return toast('未找到可阅读的主会话');
      await read(parent);
    },'open-parent'));
  }
  if(running){
    if(midTarget!==job?.id){midTarget=job?.id;midMode=midModes()[0];midRequest=null}
    updateMode();
  }else{
    midTarget='';$('reply').placeholder=localOnly()?'输入 / 使用本地命令':commandsEnabled?'继续对话，或输入 / …':'继续对话…';
  }
  $('strategy').textContent=x.occupied?'桌面占用 · 自动分叉':x.unknown?'状态未知 · 发送前重查':engine==='antigravity'?'Antigravity 续接':engine==='dsh'?'DSH · 工作区可写':engine==='codex'?`Codex · ${$('sandbox').value==='read-only'?'只读':'工作区可写'}`:$('fork').checked?'分叉续接':'原位续接';
  const chosen=engine==='claude'?[$('model').value,$('effort').value]:engine==='antigravity'?[$('mode').value,$('effort').value]:[];
  $('strategy').textContent=[...chosen,$('strategy').textContent].filter(Boolean).join(' · ');
  $('project').textContent=baseName($('cwd').value);$('progress').textContent=labels[job?.status]||'正在执行';describeQueue();
  grow();
}
const TEXT_CHUNK_LIMIT=16384;
function tailNotice(t){
  const note=t.job.log_incomplete?'部分日志未写入，请核对原生历史。':'可在主机任务日志查看更早的记录。';
  t.node.append(el('p','step','输出较长，仅显示近期片段。'+note));
}
function retain(t,e){
  const last=t.events.at(-1);
  if(e.type==='text'&&last?.type==='text'&&!t.boundary&&last.text.length+e.text.length<=TEXT_CHUNK_LIMIT)last.text+=e.text;
  else{
    if(e.type==='text'&&t.boundary)e.boundary=true;
    t.events.push(e);
  }
  t.boundary=false;t.chars+=e.text.length;
  if(t.chars<=524288&&t.events.length<=1200)return false;
  const end=t.events.length;let i=end,kept=0;
  while(i>0&&end-i<500){
    const event=t.events[i-1],size=event.type==='user'?0:event.text.length;
    if(kept+size>262144)break;
    kept+=size;i--;
  }
  if(i===end){
    const length=e.text.length;
    e.text=e.text.slice(-262144).replace(/^[\uDC00-\uDFFF]/,'');
    if(e.type==='text')t.discarded=(t.discarded||0)+length-e.text.length;
    kept=e.text.length;i--;
  }
  // Pending and held receipts still need controls and status updates after trimming.
  const dropped=t.events.slice(0,i);
  const queued=dropped.filter(x=>x.type==='user'&&['queue','held'].includes(x.action||x.mode));
  t.discarded=dropped.reduce((n,x)=>n+(x.type==='text'?x.text.length:0),t.discarded||0);
  t.events=queued.concat(t.events.slice(i));t.chars=kept;t.trimmed=true;return true;
}
async function replay(t,response,rev){
  if(!response.body)return;
  const reader=response.body.getReader(),decoder=new TextDecoder();let rest='';
  try{
    while(rev===version){
      const {value,done}=await reader.read();if(rev!==version)return;
      const lines=(rest+decoder.decode(value,{stream:!done})).split('\n');
      if(!done)rest=lines.pop();
      for(const line of lines){
        if(!line.startsWith('data:'))continue;
        const data=line.slice(5).trim();if(!data)continue;
        const e=JSON.parse(data);
        if(e.type==='user'||e.type==='queue')midEvent(t,e);
        else if(e.type==='result')t.boundary=true;
        else if(e.text)retain(t,e);
      }
      if(done)return;
    }
  }finally{await reader.cancel().catch(()=>{})}
}
function addTurn(j,prompt,local){
  const prior=local?historyRows.filter(r=>matchesPrompt(r,j,prompt)).length:0;
  const t={job:j,prompt:prompt||'本轮任务',prior,node:el('div','turn'),events:[],chars:0,skip:'',toolsLeft:0};
  turns.push(t);return t;
}
function watch(j,prompt,local){
  stream?.close();clearTimeout(indexTimer);syncSeq++;cursor='';job={...j};
  if(j.queue_id){
    for(const prior of turns)for(const ev of prior.events)if(ev.queue_id===j.queue_id){ev.action='started';prior.dirty=true}
  }
  const t=addTurn(job,prompt,local);
  if(local){
    t.node.append(block({role:'user',text:prompt}));$('thread').append(t.node);enter(t.node);
  }else renderHistory();
  bindSid(j.session);remember();dock();connect(t);requestAnimationFrame(bottom);
  for(const item of j.pending||[])midEvent(t,{...item,type:'user',id:j.id});
  if(!historyKey)scheduleIndex();
}
function bindSid(sid){
  if(!sid||current.sid===sid)return;
  // A fork has its own identity. Never send the next question to its original source.
  current.sid=sid;current.key=historyKey='';current.occupied=false;current.unknown=false;updateBackgroundJobs([]);
  before=0;pageSeq++;show('earlier',false);$('fork').checked=$('fork').disabled=false;
  remember();dock();scheduleIndex(0);
}
function scheduleIndex(delay=1800){
  clearTimeout(indexTimer);
  const rev=version;
  indexTimer=setTimeout(()=>{
    if(rev===version&&current&&!document.hidden)run(syncThread)();
  },delay);
}
function syncThread(jobs,after=false){
  if(!current)return;
  const rev=version,existing=threadSync;
  if(existing?.rev===rev&&existing.seq===syncSeq){
    if(!after)return existing.promise;
    return existing.promise.catch(()=>{}).then(()=>{if(rev===version)return syncThread()});
  }
  const request={rev,seq:++syncSeq};threadSync=request;lastSync=Date.now();
  request.promise=refreshThread(request,jobs).finally(()=>{if(threadSync===request)threadSync=null});
  return request.promise;
}
async function refreshThread({rev,seq},snapshot){
  const previousTitle=current.title;
  const [data,jobs]=await Promise.all([api('sessions'),snapshot||loadJobs()]);
  if(seq!==syncSeq||rev!==version)return;
  const known=job&&jobs.find(j=>j.id===job.id);
  if(known?.sessionArchived)return home('sessions');
  if(known?.session&&current.sid!==known.session){bindSid(known.session);updateBackgroundJobs(jobs)}
  const session=data.items.find(x=>historyKey?x.key===historyKey:x.engine===current.engine&&x.sid===current.sid);
  if(session){
    const attached=!historyKey;
    if(current.title!==previousTitle)session.title=current.title;
    current={...current,...session};historyKey=session.key;
    const title=current.title||'未命名会话';if($('subject').textContent!==title)$('subject').textContent=title;
    if(attached&&!$('drawer').open&&current.workdir)$('cwd').value=current.workdir;
    remember();
    if(attached||!stream)dock();
  }
  if(historyKey)await page();if(seq!==syncSeq||rev!==version)return;
  const handoff=jobs.find(x=>x.queue_id&&x.parent===job?.id&&!turns.some(t=>t.job.id===x.id));
  const running=jobs.find(x=>foreground(x)&&sameSession(current,x));
  const candidate=canHandoff?handoff||running:running||handoff;
  if(candidate&&candidate.id!==job?.id&&!stream){
    const previous=turns.flatMap(t=>t.events).find(e=>e.queue_id===candidate.queue_id&&e.type==='user');
    watch(candidate,previous?.text||candidate.title,false);return;
  }
  if(known&&!stream&&!active(known)){job={...job,...known};if(job.log_incomplete)showJobContext(job);dock()}
  if(job&&!historyKey&&jobSid(job)&&Date.now()/1000-job.started-(job.seconds||0)<120)scheduleIndex(3000);
  else if(historyKey&&turns.at(-1)?.done&&!turns.at(-1).synced&&turns.at(-1).retries++<3)scheduleIndex(2000);
  // Once disk history owns a completed turn, release its retained event stream.
  turns=turns.filter(t=>{
    if(!t.synced||t.events.some(e=>e.type==='error'||(e.type==='user'&&e.action==='held')))return true;
    t.node.remove();return false;
  });
  for(const t of turns)if(t.done&&!t.synced)formatTurn(t);
}
function paintEvent(t,e){
  if(e.type==='user'){paintMessage(t,e);return}
  if(e.type==='text'){
    if(e.boundary)t.live=null;
    let chunk=e.text;
    if(t.skip){
      const n=Math.min(t.skip.length,chunk.length);
      if(t.skip.slice(0,n)===chunk.slice(0,n)){t.skip=t.skip.slice(n);chunk=chunk.slice(n)}
      else t.skip='';
    }
    if(!chunk)return;
    if(!t.live){
      const a=block({role:'assistant',text:''});t.live=a.querySelector('.plain');t.live.classList.add('streaming');t.node.append(a);enter(a);
    }
    const tail=t.live.lastChild;
    if(tail?.nodeType===Node.TEXT_NODE&&tail.length+chunk.length<=TEXT_CHUNK_LIMIT)tail.appendData(chunk);
    else t.live.append(document.createTextNode(chunk));
  }else if(e.type==='tool'){
    t.live=null;if(t.toolsLeft>0){t.toolsLeft--;return}
    const steps=[{role:'tool',name:e.text,text:e.text}];
    if(t.node.lastElementChild?.extend)t.node.lastElementChild.extend(steps);else t.node.append(tools(steps));
  }else if(e.text){t.live=null;t.node.append(el('p','step '+e.type,e.text))}
}
async function formatTurn(t){
  for(const n of [...t.node.querySelectorAll('.streaming')].reverse()){
    if(!n.isConnected)break;
    n.classList.remove('streaming');const text=n.textContent;gallery(n.closest('article'),text);
    if(text.length>32000)continue;
    try{
      const v=await api('markdown',{text});if(!n.isConnected)break;
      const follow=nearBottom();n.className='md';markdown(n,v.html);if(follow)bottom();
    }catch{if(n.isConnected)toast('部分回复以纯文本显示')}
  }
}
function connect(t){
  t.flush?.();stream?.close();
  const s=stream=new EventSource(`/api/events?id=${encodeURIComponent(t.job.id)}&after=${cursor||0}`);
  const rev=version;
  let frame=0,batch=[],disconnected,previous;
  function flush(){
    if(frame)cancelAnimationFrame(frame);frame=0;
    if(s!==stream||rev!==version||!batch.length){batch=[];return}
    const events=batch;batch=[];
    const follow=nearBottom();let progress='';
    for(const v of events){
      if(v.type==='job'){
        if(active(v.job)&&!foreground(job))continue;
        job=t.job={...job,...v.job};bindSid(job.session);
        showJobContext(job);

        progress='';dock();
      }else if(v.type==='session'){
        job.session=v.sid;bindSid(v.sid);show('desktop',!!desktopCommand(current));
      }else if(v.type==='user'||v.type==='queue'){
        midEvent(t,v);
      }else if(v.type==='result'){
        t.live=null;t.boundary=true;
      }else if(v.text){
        if(retain(t,v))renderTurn(t,t.floor??-1);else paintEvent(t,v);
        progress=v.type==='text'?'正在回复…':v.type==='tool'?'正在调用 '+v.text:v.text;
      }
    }
    if(progress&&$('progress').textContent!==progress)$('progress').textContent=progress;
    if(follow)bottom();
  }
  t.flush=flush;
  s.onmessage=ev=>{
    if(s!==stream||Number(ev.lastEventId)<=Number(cursor))return;
    const v=JSON.parse(ev.data),last=batch.at(-1);
    if(v.type==='text'&&last?.type==='text'&&last.text.length+v.text.length<=TEXT_CHUNK_LIMIT)last.text+=v.text;
    else batch.push(v);
    cursor=ev.lastEventId;
    // A hidden tab may suspend animation frames while the stream is still delivering.
    if(batch.length>=128||v.type==='job'&&!active(v.job))flush();
    else if(!frame)frame=requestAnimationFrame(flush);
  };
  s.addEventListener('end',()=>{
    clearTimeout(disconnected);if(s!==stream)return;
    flush();s.close();stream=null;t.flush=null;t.done=true;t.retries=0;t.dirty=t.after>=0;
    if(canBackground){
      endedJobs.add(t.job.id);
      if(job.background===true&&!active(job)&&!backgroundTasks.some(x=>x.id===job.id))updateBackgroundJobs([...backgroundTasks,job]);
    }
    job.finishing=false;
    dock();remember();formatTurn(t);
    syncThread(undefined,true)?.catch(()=>{
      if(rev===version){toast('历史同步稍有延迟，已保留本轮回复');scheduleIndex()}
    });
  });
  s.onopen=()=>{clearTimeout(disconnected);if(previous&&stream===s)$('progress').textContent=previous;previous=''};
  s.onerror=()=>{
    clearTimeout(disconnected);
    disconnected=setTimeout(()=>{
      if(stream!==s||s.readyState===EventSource.OPEN)return;
      previous||=$('progress').textContent;$('progress').textContent='连接中断，正在续接…';
      if(s.readyState===EventSource.CLOSED&&!document.hidden)run(async()=>{
        await api('status');if(stream===s&&!document.hidden)connect(t);
      })();
    },1000);
  };
}
$('stop').onclick=run(async()=>{
  if(!foreground(job)||sending)return;
  const id=job.id,rev=version;
  const message=canHandoff?'停止当前任务及其子进程？排队消息将按顺序继续发送。':'停止本次任务及其子进程？';
  if(!confirm(message))return;
  $('stop').disabled=true;
  try{
    const result=await api('stop',canHandoff?{id,continue_queue:true}:{id});
    if(rev!==version||job?.id!==id)return;
    if(result.queued)toast(`正在停止，随后接力 ${result.queued} 条消息`);
    if(!stream)await syncThread();
  }finally{$('stop').disabled=false}
});

let retryRecording=null;
const voiceStyles={structured:'清晰结构',light:'轻度润色',formal:'正式表达',intent:'专为构建',raw:'原文'};
const voiceProviders={openai:'OpenAI',ark:'豆包 Ark',deepseek:'DeepSeek',ollama:'Ollama'};
function voiceStatus(id,text,cancellable=false){
  const bar=$(id+'Voice');bar.hidden=!text;
  if(id!=='studioText'){const b=$(id+'Restore');b.hidden=true;b.onclick=null}
  const status=bar.querySelector('span');if(status.textContent!==text)status.textContent=text;
  const cancel=bar.querySelector('button');cancel.hidden=!cancellable;
  cancel.textContent=voice?.submitted?'停止等待':'取消';
  show(id+'Retry',retryRecording?.id===id);
  const meter=bar.querySelector('.voice-meter');meter.hidden=!(voice?.id===id&&voice.recording&&voice.processor);
  if(!meter.hidden)meter.style.setProperty('--level',String(Math.min(1,Math.sqrt(voice.level)*2.5)));
}
function voiceResult(id,n,at,result){
  const style=voiceStyles[result.style]||result.style,provider=voiceProviders[result.provider]||result.provider;
  const detail=result.degraded?'润色不可用 · 已插入原文':!provider?'仅转写 · 未润色':`已润色 · ${style} · ${provider}`;
  voiceStatus(id,result.warning?detail+' · '+result.warning:detail);
  if(!result.raw||result.raw===result.text||result.degraded)return;
  const b=$(id+'Restore'),inserted=n.value;b.hidden=false;
  b.onclick=()=>{
    if(n.value!==inserted||n.value.length-result.text.length+result.raw.length>n.maxLength){voiceStatus(id,'请在语修历史查看原文');return}
    n.setRangeText(result.raw,at,at+result.text.length,'end');n.dispatchEvent(new Event('input',{bubbles:true}));n.focus();
  };
}
function dropRecording(id){
  if(!retryRecording||id&&retryRecording.id!==id)return;
  const previous=retryRecording.id;retryRecording=null;voiceStatus(previous,'');
}
function releaseMic(v){
  clearInterval(v.timer);clearTimeout(v.stopTimer);
  if(v.processor){v.processor.onaudioprocess=null;v.processor.disconnect();v.source.disconnect()}
  if(v.ctx&&v.ctx.state!=='closed')v.ctx.close().catch(()=>{});
  v.ctx=v.processor=v.source=null;
  if(v.track)v.track.onmute=v.track.onunmute=v.track.onended=null;
  v.stream?.getTracks().forEach(track=>track.stop());v.stream=v.track=null;
  if(v.recorder){
    v.recorder.ondataavailable=v.recorder.onstop=v.recorder.onerror=null;
    if(v.recorder.state!=='inactive')try{v.recorder.stop()}catch{}
    v.recorder=null;
  }
}
function cancelVoice(message=''){
  const v=voice;if(!v)return;
  voice=null;v.abort.abort();clearTimeout(v.timeout);releaseMic(v);
  v.parts.length=v.chunks.length=0;v.clips=null;v.button.replaceChildren(icon('mic'));
  v.button.classList.remove('recording');v.button.setAttribute('aria-label',v.label);v.button.disabled=false;
  if(v.id==='studioText')studioControls();
  voiceStatus(v.id,message);$('submit').disabled=sending;$('expand').disabled=sending;grow();
}
function elapsed(start){
  const n=Math.floor((Date.now()-start)/1000);
  return `${String(Math.floor(n/60)).padStart(2,'0')}:${String(n%60).padStart(2,'0')}`;
}
function encodeWav(chunks,sampleRate){
  const frames=chunks.reduce((n,c)=>n+c.length,0),ratio=sampleRate/16000;
  const count=Math.min(120*16000,Math.floor(frames/ratio)),buffer=new ArrayBuffer(44+count*2),out=new DataView(buffer);
  const tag=(offset,text)=>{for(let i=0;i<text.length;i++)out.setUint8(offset+i,text.charCodeAt(i))};
  tag(0,'RIFF');out.setUint32(4,36+count*2,true);tag(8,'WAVEfmt ');out.setUint32(16,16,true);
  out.setUint16(20,1,true);out.setUint16(22,1,true);out.setUint32(24,16000,true);out.setUint32(28,32000,true);
  out.setUint16(32,2,true);out.setUint16(34,16,true);tag(36,'data');out.setUint32(40,count*2,true);
  // Integrate across fractional sample boundaries without concatenating the captured PCM.
  let c=0,j=0,pos=0;
  for(let i=0;i<count;i++){
    const end=(i+1)*ratio;let sum=0;
    while(pos<end&&c<chunks.length){
      const next=Math.min(Math.floor(pos)+1,end);sum+=chunks[c][j]*(next-pos);pos=next;
      if(Number.isInteger(next)&&++j===chunks[c].length){c++;j=0}
    }
    const sample=Math.max(-1,Math.min(1,sum/ratio));out.setInt16(44+i*2,Math.round(sample*(sample<0?32768:32767)),true);
  }
  return new Blob([buffer],{type:'audio/wav'});
}
function capturePCM(v){
  const ctx=v.ctx;if(!ctx)return;
  try{
    v.rate=ctx.sampleRate;v.source=ctx.createMediaStreamSource(v.stream);
    const processor=ctx.createScriptProcessor(1024,1,1);
    processor.onaudioprocess=e=>{
      if(voice!==v||!v.recording)return;
      const data=e.inputBuffer.getChannelData(0);let power=0;
      for(const x of data)power+=x*x;
      v.level=Math.sqrt(power/data.length);v.lastPCM=Date.now();
      if(v.level>0.001)v.lastSignal=v.lastPCM;
      if(v.frames<v.rate*120){v.chunks.push(data.slice());v.frames+=data.length}
    };
    v.source.connect(processor);processor.connect(ctx.destination);v.processor=processor;
  }catch{v.source?.disconnect();v.source=null}
}
function captureBackup(v){
  if(!window.MediaRecorder)return;
  const mimeType=['audio/webm;codecs=opus','audio/webm','audio/mp4','audio/ogg;codecs=opus'].find(t=>MediaRecorder.isTypeSupported?.(t));
  for(const options of [{...(mimeType?{mimeType}:{}),audioBitsPerSecond:32000},{}]){
    try{
      const rec=v.recorder=new MediaRecorder(v.stream,options);
      rec.ondataavailable=e=>{
        if(voice!==v||v.recorder!==rec||!e.data.size||v.backupFull)return;
        v.backupBytes+=e.data.size;
        if(v.backupBytes>VOICE_LIMIT){v.backupFull=true;v.parts.length=0;return}
        v.parts.push(e.data);v.lastPart=Date.now();
      };
      rec.onerror=()=>{if(voice===v&&v.recorder===rec){v.recorderBroken=true;if(!v.processor)stopRecording(v,true)}};
      rec.onstop=()=>{
        if(voice!==v||v.recorder!==rec||v.submitted)return;
        if(v.recording&&v.processor&&v.track.readyState==='live'){v.recorderBroken=true;return}
        if(v.recording)v.interrupted=true;
        finishVoice(v);
      };
      rec.start(1000);return;
    }catch{v.recorder=null}
  }
}
function stopRecording(v,interrupted=false){
  if(voice!==v||!v.recording)return;
  v.recording=false;v.stopped=Date.now();v.interrupted=interrupted;v.button.disabled=true;clearInterval(v.timer);
  if(v.recorder?.state==='recording'){
    try{v.recorder.stop();v.stopTimer=setTimeout(()=>finishVoice(v),1500);return}catch{}
  }
  finishVoice(v);
}
function keepRecording(v,message,alternate=false){
  if(alternate&&v.clips.length>1)v.clips.reverse();
  retryRecording={id:v.id,clips:v.clips,query:v.query,cursor:v.cursor,before:v.before};
  cancelVoice(message+' · 录音已保留');
}
function finishVoice(v){
  if(voice!==v||v.submitted)return;
  v.recording=false;
  const type=v.recorder?.mimeType||v.parts[0]?.type||'application/octet-stream';
  releaseMic(v);
  const duration=v.frames/v.rate,seconds=((v.stopped||Date.now())-v.start)/1000;
  const wav=duration>=.15&&v.lastSignal?encodeWav(v.chunks,v.rate):null;
  const blob=v.parts.length?new Blob(v.parts,{type}):null;
  const preferBackup=!v.recorderBroken&&seconds-duration>Math.max(.35,seconds*.08);
  v.clips=(preferBackup?[blob,wav]:[wav,blob]).filter(x=>x&&x.size>0&&x.size<=VOICE_LIMIT);
  v.parts.length=v.chunks.length=0;
  if(!v.clips.length)return cancelVoice(v.backupFull?'录音超过 15 MiB，请分段录制':'未采集到有效音频，请检查麦克风');
  if(v.interrupted)return keepRecording(v,'麦克风中断，可转写已录部分');
  submitVoice(v);
}
async function submitVoice(v){
  v.submitted=true;v.button.disabled=true;v.button.classList.remove('recording');
  if(v.id==='studioText')studioControls();
  voiceStatus(v.id,'主机转写中 · 停止等待不会撤回',true);
  try{
    v.timeout=setTimeout(()=>v.abort.abort(),300000);
    const response=await fetch('/api/transcribe'+v.query,{method:'POST',body:v.clips[0],signal:v.abort.signal});
    if(voice!==v)return;
    if(response.status===401){lock();return}
    const result=await response.json();if(voice!==v)return;
    if(!response.ok||!result.text){keepRecording(v,result.error||'未识别到语音',response.status===422);return}
    if(v.id==='studioText'){cancelVoice();studioDraft(result);await refreshStudio();return}
    const n=$(v.id),at=n.value===v.before?v.cursor:n.selectionEnd;
    if(n.value.length+result.text.length>n.maxLength){keepRecording(v,'输入框剩余空间不足，请先缩短文字');return}
    n.setRangeText(result.text,at,at,'end');cancelVoice();
    n.dispatchEvent(new Event('input',{bubbles:true}));n.focus();n.scrollTop=n.scrollHeight;
    voiceResult(v.id,n,at,result);
  }catch(e){if(voice===v)keepRecording(v,e.name==='AbortError'?'转写超时':'转写失败，请检查网络')}
}
function startVoice(id){
  const n=$(id),button=$(id+'Mic');
  voice={id,button,label:button.getAttribute('aria-label'),cursor:n.selectionEnd,before:n.value,parts:[],chunks:[],frames:0,backupBytes:0,level:0,abort:new AbortController()};
  $('submit').disabled=true;$('expand').disabled=true;grow();return voice;
}
function retryVoice(id){
  if(voice||sending||retryRecording?.id!==id||id==='studioText'&&studioBusy)return;
  const v=Object.assign(startVoice(id),retryRecording);retryRecording=null;submitVoice(v);
}
function recordingTick(v){
  if(voice!==v||!v.recording)return;
  const now=Date.now(),age=now-v.start;
  if(age>=119000)return stopRecording(v);
  const stalled=now-(v.lastPCM||v.start)>2000;
  const noData=stalled&&now-(v.lastPart||v.start)>3000;
  const quiet=now-(v.lastSignal||v.start)>2500;
  const status=v.muted?'麦克风中断，请检查音频设备':noData?'未收到音频，请检查麦克风':v.processor&&!stalled?(quiet?'未检测到声音':'录音中'):'备用录音中';
  const mode=v.settings?.auto_polish===false?'自动润色关':v.settings?`自动润色开 · ${voiceProviders[v.settings.provider]||v.settings.provider}`:'自动润色 · 按主机设置';
  voiceStatus(v.id,`${status} ${elapsed(v.start)} · ${mode}`,true);
}
async function recordVoice(id){
  if(sending)return;
  if(voice){if(voice.id===id)stopRecording(voice);return}
  dropRecording();
  if(!navigator.mediaDevices?.getUserMedia){voiceStatus(id,'请用支持录音的浏览器，通过 HTTPS 打开天枢');return}
  const v=startVoice(id);voiceStatus(id,'正在等待麦克风权限…',true);
  try{
    const mic=navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true,autoGainControl:true}});
    try{v.ctx=new (window.AudioContext||window.webkitAudioContext)();v.ctx.resume().catch(()=>{})}catch{}
    if(id==='studioText'){
      v.settings={...studioChoice(),auto_polish:true};studioControls();
      v.query='?'+new URLSearchParams({...studioChoice(),source:'studio',save:1,polish:1});
    }else{
      v.query='?source=web&save=1';
      api('dictation?settings=1').then(({settings})=>{
        if(voice!==v||v.submitted)return;
        v.settings=settings;
        v.query='?'+new URLSearchParams({source:'web',save:1,polish:Number(settings.auto_polish),style:settings.style,provider:settings.provider});
        recordingTick(v);
      }).catch(()=>{});
    }
    v.stream=await mic;
    if(voice!==v){releaseMic(v);return}
    v.track=v.stream.getAudioTracks()[0];
    if(!v.track||v.track.readyState==='ended')return cancelVoice('麦克风连接中断，请重新选择设备');
    v.muted=v.track.muted;
    v.track.onmute=()=>{v.muted=true;recordingTick(v)};
    v.track.onunmute=()=>{v.muted=false;recordingTick(v)};
    v.track.onended=()=>stopRecording(v,true);
    v.start=Date.now();v.recording=true;capturePCM(v);captureBackup(v);
    if(!v.processor&&!v.recorder)return cancelVoice('浏览器无法启用录音，请切换浏览器重试');
    v.button.replaceChildren(icon('stop'));v.button.classList.add('recording');v.button.setAttribute('aria-label','停止并转写');
    if(id==='studioText')studioControls();
    recordingTick(v);v.timer=setInterval(()=>recordingTick(v),200);
  }catch(e){if(voice===v)cancelVoice(e.name==='NotAllowedError'?'麦克风未授权，请在浏览器设置中允许录音':'无法启动录音，请检查麦克风或浏览器')}
}
for(const id of ['reply','prompt','studioText']){
  if(id!=='studioText')$(id).addEventListener('input',()=>{if(!voice&&retryRecording?.id!==id)voiceStatus(id,'')});
  $(id+'Mic').onclick=()=>recordVoice(id);
  $(id+'Retry').onclick=()=>retryVoice(id);
  $(id+'Voice').querySelector('button').onclick=()=>cancelVoice();
}
$('prompt').addEventListener('input',()=>{const n=$('prompt');n.style.height='auto';n.style.height=n.scrollHeight+'px'});
window.addEventListener('pagehide',()=>{cancelVoice();dropRecording()});
const reply=$('reply'),commandMenu=$('commandMenu'),commandCatalog=new Map();
let commandsEnabled=false,commandSeq=0,commandIndex=0,closeTimer;
function closeCommands(now=false){
  commandSeq++;reply.removeAttribute('aria-activedescendant');
  const finish=()=>{show('commandMenu',false);commandMenu.classList.remove('leaving');commandMenu.replaceChildren()};
  clearTimeout(closeTimer);
  if(now||commandMenu.hidden||reduced.matches)return finish();
  commandMenu.classList.add('leaving');closeTimer=setTimeout(finish,130);
}
function commandViewport(){
  const v=window.visualViewport;if(!v||!commandsEnabled)return;
  const gap=document.activeElement===reply&&v.scale===1?Math.max(0,innerHeight-v.height-v.offsetTop):0;
  $('dock').style.setProperty('--keyboard-gap',gap+'px');$('dock').style.setProperty('--visible-height',v.height+'px');
}
for(const name of ['resize','scroll'])window.visualViewport?.addEventListener(name,commandViewport);
reply.addEventListener('focus',commandViewport);
reply.addEventListener('blur',()=>requestAnimationFrame(()=>{commandViewport();if(!commandMenu.contains(document.activeElement)&&document.activeElement!==reply)closeCommands()}));
function selectCommand(i){
  const nodes=commandMenu.children;if(!nodes.length)return;
  nodes[commandIndex]?.setAttribute('aria-selected','false');commandIndex=(i+nodes.length)%nodes.length;
  const row=nodes[commandIndex];row.setAttribute('aria-selected','true');reply.setAttribute('aria-activedescendant',row.id);
  if(row.offsetTop<commandMenu.scrollTop)commandMenu.scrollTop=row.offsetTop-5;
  else if(row.offsetTop+row.offsetHeight>commandMenu.scrollTop+commandMenu.clientHeight)commandMenu.scrollTop=row.offsetTop+row.offsetHeight-commandMenu.clientHeight+5;
}
function rankCommand(name,q){
  if(name===q)return 0;if(name.startsWith(q))return 1;if(name.includes(q))return 2;
  let i=0;for(const c of name)if(c===q[i])i++;return i===q.length?3:4;
}
async function suggestCommands(){
  const text=reply.value;
  if(!commandsEnabled||sending||!current||!/^\/[^\s/]*$/u.test(text))return closeCommands(true);
  const seq=++commandSeq,k=current.engine;
  let cached=commandCatalog.get(k);
  if(!cached||Date.now()>=cached.until){
    cached={data:api('commands?engine='+encodeURIComponent(k)),until:Date.now()+60000};
    commandCatalog.set(k,cached);
  }
  let commands;
  try{({commands}=await cached.data)}catch{commandCatalog.delete(k);if(seq===commandSeq){closeCommands();toast('命令列表暂不可用，请重试')}return}
  if(seq!==commandSeq||reply.value!==text||current?.engine!==k)return;
  const q=text.slice(1).toLowerCase(),labels={local:'本地',terminal:'终端',skill:'技能',cli:'CLI'};
  const hits=commands.filter(c=>!localOnly()||c.kind==='local').map(c=>[rankCommand(c.name.toLowerCase(),q),c]).filter(([i])=>i<4).sort(([a],[b])=>a-b);
  if(!hits.length)return closeCommands();
  const opening=commandMenu.hidden||commandMenu.classList.contains('leaving');clearTimeout(closeTimer);commandMenu.classList.remove('leaving');
  const nodes=hits.map(([,c],i)=>{
    const row=button('',()=>{
      reply.value='/'+c.name+(c.args?' ':'');pending='';closeCommands(true);grow();reply.focus({preventScroll:true});reply.setSelectionRange(reply.value.length,reply.value.length);
    });
    row.dataset.command=c.name;row.id='command-'+i;row.tabIndex=-1;row.setAttribute('role','option');row.setAttribute('aria-selected','false');
    row.append(el('strong','','/'+c.name),el('span','',c.description),el('small','',labels[c.kind]||'CLI'));
    row.title=['/'+c.name,c.args,c.description].filter(Boolean).join(' ');return row;
  });
  commandMenu.replaceChildren(...nodes);show('commandMenu');commandMenu.scrollTop=0;selectCommand(0);if(opening)enter(commandMenu);
}
commandMenu.onmousedown=e=>e.preventDefault();
document.addEventListener('pointerdown',e=>{if(!commandMenu.hidden&&!commandMenu.contains(e.target)&&e.target!==reply)closeCommands()});
const desktopShortcut=matchMedia('(any-hover: hover) and (any-pointer: fine)');
const composing=new WeakSet();
for(const input of [reply,$('prompt')]){
  input.addEventListener('compositionstart',()=>composing.add(input));
  input.addEventListener('compositionend',()=>composing.delete(input));
  input.addEventListener('blur',()=>composing.delete(input));
  input.addEventListener('keydown',e=>{
    if(!desktopShortcut.matches||e.key!=='Enter'||!(e.ctrlKey||e.metaKey)||e.altKey||e.shiftKey||e.isComposing||e.keyCode===229||composing.has(input))return;
    e.preventDefault();if(e.repeat)return;
    if(input===reply){
      if(!$('composer').hidden&&!$('go').disabled){closeCommands(true);$('go').click()}
    }else if($('drawer').open&&!$('submit').disabled&&input.value.trim())$('send').requestSubmit($('submit'));
  });
}
reply.onkeydown=e=>{
  if(e.isComposing||e.keyCode===229||composing.has(reply)||e.shiftKey||e.ctrlKey||e.metaKey||e.altKey||commandMenu.hidden||commandMenu.classList.contains('leaving'))return;
  if(!['ArrowUp','ArrowDown','Escape','Enter','Tab'].includes(e.key))return;
  e.preventDefault();
  if(e.key==='Escape')closeCommands();
  else if(e.key==='Enter'||e.key==='Tab')commandMenu.children[commandIndex]?.click();
  else selectCommand(commandIndex+(e.key==='ArrowUp'?-1:1));
};
function autoConfirm(){return localStorage.hubAutoConfirm==='1'}
function updateSendHint(){
  const text=reply.value.trim(),remember=autoConfirm();
  const hint=localOnly()?'只读会话 · 仅可使用本地命令':commandsEnabled&&text.startsWith('/')?'本地命令不计费，CLI 与技能按原路由执行':(foreground(job)||stream)&&midMode==='interrupt'?'发送即停止当前任务，并确认改派与费用':'';
  show('sendOptions',!!text);show('replyConsent',!hint);show('sendHint',!!text&&(!!hint||!remember));
  $('sendHint').textContent=hint||(remember?'':'发送即确认本次路由、权限与费用');
  $('go').setAttribute('aria-label',remember?'发送':'发送并确认本次路由、权限与费用');
}
function syncConsent(){
  const remember=autoConfirm();
  $('confirmed').checked=$('replyConfirm').checked=remember;
  $('replyConsentText').textContent=remember?'已记住确认 · 取消勾选可恢复':'记住确认';
  $('consentText').textContent=remember?'已记住路由、权限与费用确认 · 取消勾选可恢复':'确认路由、权限与费用，本浏览器以后不再提示';
  if(sheet!=='edit')$('submit').textContent=sheet==='new'?'派发任务':'发送消息';
  updateSendHint();
}
for(const id of ['confirmed','replyConfirm'])$(id).onchange=e=>{
  localStorage.hubAutoConfirm=e.target.checked?'1':'0';
  invalidate();
};
window.addEventListener('storage',e=>{if(e.key==='hubAutoConfirm'||e.key===null)invalidate()});
let replySize={};
window.addEventListener('resize',()=>{if(current)grow()},{passive:true});
function grow(){
  const text=reply.value.trim(),slash=commandsEnabled&&text.startsWith('/');
  updateSendHint();
  const width=reply.clientWidth;
  if(width&&(reply.value!==replySize.value||width!==replySize.width)){
    reply.style.height='auto';reply.style.height=reply.scrollHeight+'px';
    replySize={value:reply.value,width:reply.clientWidth};
  }
  $('go').disabled=!text||sending||!!voice||(localOnly()&&!slash);
}
$('reply').oninput=()=>{pending='';grow();suggestCommands()};$('expand').onclick=()=>{show('quick',$('quick').hidden);if(nearBottom())requestAnimationFrame(bottom)};
for(const [target,id] of [['quick','reply'],['shortcuts','prompt']])for(const p of phrases)$(target).append(button(p,()=>{
  $(id).value+=($(id).value?'\n':'')+p;$(id).dispatchEvent(new Event('input',{bubbles:true}));$(id).focus();if(id==='reply')show('quick',false);
}));
function pickEngine(k){
  engine=k;for(const b of $('runners').children)b.setAttribute('aria-pressed',String(b.dataset.engine===k));
  show('modelField',k==='claude');show('nameField',k==='claude'&&!current);show('modeField',k==='antigravity');show('sandboxField',k==='codex');show('effortField',['claude','antigravity'].includes(k));show('split',!!current&&k==='claude');
  show('dshMode',k==='dsh');
  const effort=$('effort'),previous=effort.value;
  const levels=k==='antigravity'?['none','low','medium','high','xhigh','max']:['low','medium','high'];
  effort.replaceChildren(new Option('继承默认',''),...levels.map(level=>new Option(level,level)));
  if(levels.includes(previous))effort.value=previous;
}
function configure(x){
  $('send').reset();pickEngine(x?.engine||runners[0]);$('cwd').value=x?.workdir||x?.cwd||projects[0]||'';$('fork').checked=$('fork').disabled=!!x?.occupied;
  if(x?.model)$('model').value=x.model;if(x?.effort)$('effort').value=x.effort;if(x?.mode)$('mode').value=x.mode;
  $('sandbox').value=x?.sandbox==='read-only'?'read-only':'workspace-write';
  applyCommandSettings(x?.commandSettings);syncConsent();
}
function applyCommandSettings(settings={}){
  for(const id of ['model','effort','mode','sandbox','cwd'])if(typeof settings[id]==='string')$(id).value=settings[id];
  if(typeof settings.fork==='boolean')$('fork').checked=$('fork').disabled||settings.fork;
}
function fields(){
  const d={engine,cwd:$('cwd').value.trim()};if(current?.key)d.source=current.key;else if(current&&job?.id)d.parent=job.id;
  if(engine==='claude')Object.assign(d,{model:$('model').value,fork:$('fork').checked,name:$('name').value});
  if(engine==='antigravity')d.mode=$('mode').value;
  if(engine==='codex')d.sandbox=$('sandbox').value;
  if(['claude','antigravity'].includes(engine))d.effort=$('effort').value;
  return d;
}
function invalidate(){checking++;plan=null;pending='';syncConsent();$('warning').textContent='';$('sendError').textContent='';$('submit').disabled=!!voice||sending}
$('send').oninput=e=>{if(e.target.id!=='confirmed')invalidate()};
function projectButtons(){
  $('dirs').replaceChildren(...projects.map(p=>new Option(p,p)));
  const fav=[...new Set([projects[0],current?.workdir,...items.map(x=>x.workdir),...projects])].filter(p=>p&&projects.includes(p)).slice(0,10);
  $('projects').replaceChildren(...fav.map(p=>button(baseName(p),()=>{$('cwd').value=p;invalidate()})));
}
async function preflight(){
  const seq=++checking,rev=version;plan=null;$('submit').disabled=true;$('sendError').textContent='';$('warning').textContent='正在核对目录与会话状态…';
  try{
    const result=await api('prepare',fields());if(seq!==checking||rev!==version)return false;
    if(current&&(!current.sid||result.resume!==current.sid||result.engine!==current.engine))throw Error('会话标识不一致，请刷新对话后重试');
    plan=result;$('cwd').value=result.cwd;
    if(engine==='claude'){
      if($('fork').disabled&&!result.occupied)$('fork').checked=false;
      $('fork').disabled=result.occupied;if(result.occupied)$('fork').checked=true;
      if(current){current.occupied=result.occupied;current.unknown=result.warnings.some(w=>w.includes('状态查询'))}
    }
    const way=!current?'新建会话':result.occupied?'桌面占用 · 自动分叉':result.fork?'分叉续接':'原位续接';
    $('warning').textContent=[engines[engine]+' · '+way,...result.warnings,...(result.memory_warn?['内存已达 90%，仍可发送']:[])].join('\n');return true;
  }catch(e){if(seq===checking){$('warning').textContent='';$('sendError').textContent=e.message}return false}
  finally{if(seq===checking)$('submit').disabled=false}
}
async function openSheet(kind,prepared=false){
  if(!runners.length)throw Error('主机尚无可派单引擎');
  if(voice)return;
  voiceStatus('prompt','');
  sheet=kind;const fresh=kind==='new';if(fresh){configure(null);$('prompt').style.height=''}
  $('action').textContent=fresh?'新任务':kind==='edit'?'续接设置':'确认续接';$('submit').textContent=fresh?'派发任务':kind==='edit'?'保存设置':'发送消息';
  show('runners',fresh);show('writing',fresh);show('consent',kind!=='edit');$('prompt').required=fresh;
  syncConsent();
  if(!prepared){$('sendError').textContent='';$('warning').textContent='';plan=null}
  else if(plan&&!autoConfirm())$('submit').textContent='仅确认本次并发送';
  projectButtons();$('drawer').showModal();$('drawer').scrollTop=0;
  if(!fresh&&!prepared)await preflight();
}
function busy(on){
  sending=on;$('submit').disabled=on;$('close').disabled=on;$('reply').readOnly=on;
  for(const k of ['settings','expand','latest','back','replyMic','promptMic'])$(k).disabled=on;
  for(const b of $('quick').children)b.disabled=on;
  grow();
}
async function dispatch(text){
  const rev=version,append=!!current;
  pending||=crypto.randomUUID().replaceAll('-','');
  const d={...fields(),prompt:text,confirmed:true,request:pending,acknowledged:plan.warnings};
  remember(pending);
  const preview=append?block({role:'user',text}):null;
  if(preview){$('thread').append(preview);bottom()}
  try{
    const x=await api('jobs',d);if(rev!==version)return;
    preview?.remove();
    if($('drawer').open)dismiss($('drawer'));pending='';plan=null;
    if(!append){view({engine:x.engine,sid:jobSid(x),title:x.title||text.slice(0,80),cwd:x.cwd,workdir:x.cwd})}
    voiceStatus('reply','');$('reply').value='';show('quick',false);watch(x,text,true);
  }catch(e){
    if(rev!==version)return;
    preview?.remove();
    plan=null;syncConsent();$('warning').textContent='';$('sendError').textContent=e.message+'。如连接中断，请先查任务记录。';
    if(!$('drawer').open)await openSheet('reply',true);
  }
}
$('new').onclick=run(()=>openSheet('new'));
$('settings').onclick=run(()=>openSheet('edit'));
function commandCard(text,message,download){
  const card=el('article','command-card');card.setAttribute('role','status');
  card.append(el('strong','','⌘  '+text.split(/\s/,1)[0].slice(0,70)),el('p','',message));
  if(download&&download.startsWith('/api/relay/file?')){
    const link=el('a','','下载 Markdown');link.href=download;link.download='';link.prepend(icon('download'));card.append(link);
  }
  const cards=$('thread').querySelectorAll(':scope > .command-card');if(cards.length>=20)cards[0].remove();
  $('thread').append(card);enter(card);requestAnimationFrame(bottom);
}
async function handleCommand(text){
  closeCommands(true);
  const rev=version,k=current.engine,{name,source,parent,engine:ignored,...settings}=fields();
  busy(true);let result;
  try{result=await api('command',{text,key:current.key||'',jobId:job?.id||'',engine:k,settings})}
  catch(e){if(rev===version)commandCard(text,e.message);return true}
  finally{busy(false)}
  if(rev!==version)return true;
  if(result.kind==='passthrough'){
    if(!localOnly())return false;
    commandCard(text,'此会话仅支持本地命令，未发送到引擎。');return true;
  }
  if(result.kind!=='local'&&result.kind!=='blocked')throw Error('未确认命令处理结果，未发送到引擎');
  reply.value='';pending='';midRequest=null;plan=null;voiceStatus('reply','');show('quick',false);grow();
  commandCard(text,result.message||'命令已处理',result.download);
  if(result.kind==='blocked')return true;
  switch(result.action){
    case 'rename':
      current.title=result.title;$('subject').textContent=result.title;
      for(const item of items)if(item.engine===k&&item.sid===current.sid)item.title=result.title;
      break;
    case 'settings':
      current.commandSettings={...current.commandSettings,...result.settings};applyCommandSettings(result.settings);dock();break;
    case 'theme':
      if(result.theme==='toggle')$('theme').click();else{localStorage.theme=result.theme;theme()}break;
    case 'new':
      if(!runners.includes(k)){toast('本机未启用该引擎派单');break}
      await home('sessions');if(current)break;
      await openSheet('new');pickEngine(k);$('prompt').focus();break;
    case 'resume':
      filter='';$('search').value='';await home('sessions');if(!current)$('search').focus();break;
    case 'delete':
      readerDelete();if(!$('readerDelete').hidden)$('readerDelete').click();else toast('会话尚未建立索引，暂时不能归档');break;
    case 'stop':if(!stream)await syncThread();break;
  }
  return true;
}
$('go').onclick=run(async()=>{
  const text=$('reply').value.trim();if(!text||sending||!current||voice)return;
  if(commandsEnabled&&text.startsWith('/')&&await handleCommand(text))return;
  if(localOnly())return;
  if(foreground(job)||stream)return sendDuring(text);
  const rev=version;busy(true);
  try{
    const valid=await preflight();if(rev!==version)return;
    if(!valid||(!autoConfirm()&&(plan.warnings.length||plan.occupied||plan.fork)))return openSheet('reply',true);
    await dispatch(text);
  }finally{busy(false)}
});
$('close').onclick=()=>dismiss($('drawer'));$('drawer').onclose=()=>{cancelVoice();dropRecording('prompt');voiceStatus('prompt','');checking++;$('submit').disabled=false;dock()};
$('send').onsubmit=async e=>{
  e.preventDefault();if(sending||voice||$('drawer').classList.contains('leaving'))return;
  if(!runners.includes(engine)){$('sendError').textContent='此引擎不可用，请重新选择';return}
  if(!plan){
    if(!await preflight()||!$('drawer').open||$('drawer').classList.contains('leaving'))return;
    if(sheet!=='edit'&&!autoConfirm()){
      $('warning').textContent+=' · 请确认本次路由、权限与费用';
      $('submit').textContent=sheet==='new'?'仅确认本次并派发':'仅确认本次并发送';return;
    }
  }
  if(sheet==='edit'){dismiss($('drawer'));return}

  const text=$(sheet==='new'?'prompt':'reply').value.trim();if(!text){$('sendError').textContent='请输入任务内容';return}
  busy(true);try{await dispatch(text)}finally{busy(false)}
};
$('drawer').onclick=e=>{if(e.target===$('drawer')&&!sending)dismiss($('drawer'))};
const inbox=(()=>{
  const dialog=$('inbox'),form=$('inboxForm'),banner=$('inboxBanner');
  const fields=form.elements,baseTitle=document.title;
  const typeNames={'job.completed':'任务完成','job.failed':'任务失败','job.cancelled':'任务中断','job.needs_attention':'需确认','system.alert':'系统通知'};
  const filters={all:'全部',unread:'未读',task:'任务',attention:'需确认',system:'系统'};
  const symbols={'job.completed':'done','job.failed':'failure','job.cancelled':'interrupted','job.needs_attention':'alert','system.alert':'bell'};
  const switches={inboxMaster:{enabled:'接收通知'},inboxTypes:{completed:'任务完成',failed:'任务失败与中断',attention:'需人工确认',system:'系统与脚本通知'},inboxQuiet:{muted:'立即静音',dnd:'定时免打扰'},inboxUrgent:{urgent:'任务失败与需确认时仍提醒'},inboxDevice:{browser:'浏览器系统通知',push:'后台 Web Push · 锁屏或关页',foreground:'前台打开时也同步到系统通知栏'},inboxFeedback:{sound:'提示音',vibrate:'震动',desktop:'电脑桌面通知'},inboxWebhook:{webhook_enabled:'自定义 Webhook'}};
  const preferenceKeys=[];
  let enabled=false,snapshot=null,feed=null,category='all',epoch=0,revision=0,seen=0,activeBanner,noticeTimer,fadeTimer,hideTimer,syncTimer,audio,connecting;
  let pendingId=new URLSearchParams(location.search).get('notification');
  const deviceId=()=>localStorage.hubDeviceId||(localStorage.hubDeviceId=crypto.randomUUID());
  const isVisible=()=>!document.hidden&&!$('app').hidden;
  const selected=x=>category==='all'||(category==='unread'?!x.read_at:x.category===category);
  const sameThread=x=>!!current&&((x.job_id&&x.job_id===job?.id)||(x.session_id&&x.engine===current.engine&&x.session_id===current.sid));
  const testId=id=>typeof id==='string'&&/^[a-zA-Z0-9_-]{1,128}$/.test(id);
  function say(message){
    if(!dialog.open)return toast(message);
    clearTimeout(noticeTimer);$('inboxNotice').textContent=message;show('inboxNotice');noticeTimer=setTimeout(()=>show('inboxNotice',false),3200);
  }
  function handle(fn){return async e=>{
    const button=e.currentTarget;if(button.disabled)return;button.disabled=true;
    try{await fn(e)}catch(err){say(err.message)}finally{
      button.disabled=false;
      if(button===fields.push||button===fields.browser)permission();
      else if(button===$('inboxReadAll')||button===$('inboxClear'))draw();
    }
  }}
  function option(group,name,text,value){
    const label=el('label','inbox-option',text),input=el('input');input.type='checkbox';input.name=name;
    if(value)input.value=value;label.append(input);$(group).append(label);
  }
  for(const [group,entries] of Object.entries(switches))for(const [key,label] of Object.entries(entries)){
    option(group,key,label);if(group!=='inboxDevice')preferenceKeys.push(key);
  }
  for(const [key,label] of Object.entries(typeNames))option('webhookTypes','webhook_types',label,key);
  for(const [key,label] of Object.entries(filters)){
    const b=button(label,()=>{category=key;draw();dialog.scrollTop=0});b.dataset.kind=key;$('inboxFilters').append(b);
  }
  function badging(count){
    const n=Number(count)||0;show('bellBadge',n>0);$('bellBadge').textContent=n>99?'99+':String(n);
    $('bell').setAttribute('aria-label',n?`通知中心，${n} 条未读`:'通知中心');
    document.title=n?`(${n}) ${baseTitle}`:baseTitle;
    const result=n?navigator.setAppBadge?.(n):navigator.clearAppBadge?.();result?.catch(()=>{});
  }
  function symbol(i,x){i.className='event-symbol '+x.severity;i.replaceChildren(icon(symbols[x.type]||'bell'))}
  function row(x){
    const article=el('article','event-row'+(x.read_at?'':' unread'));article.dataset.id=x.id;
    const main=button('',()=>open(x),'event-main'),mark=el('i'),content=el('div','grow'),head=el('div','bar');
    symbol(mark,x);head.append(el('strong','grow',x.title),el('time','',relative(x.created_at)));
    content.append(head);if(x.body)content.append(el('p','',x.body));main.append(mark,content);
    const actions=el('div','bar event-actions'),meta=el('span','grow');
    const source=engines[x.engine]||x.source||'';meta.append(el('b','',typeNames[x.type]||'系统通知'));
    if(source)meta.append(el('span','','· '+source));actions.append(meta);
    for(const [kind,label] of [['read','已读'],['dismiss','忽略']]){
      if(kind==='read'&&x.read_at)continue;
      const b=el('button','event-'+kind,label);b.onclick=handle(()=>sync(kind,{id:x.id}));
      if(kind==='read')b.prepend(icon('check'));actions.append(b);
    }
    article.append(main,actions);return article;
  }
  function draw(){
    if(!snapshot)return;
    const {settings,items,unread}=snapshot;
    badging(unread);
    if(!dialog.open)return;
    $('inboxMute').setAttribute('aria-pressed',String(settings.muted));
    $('inboxMute').title=settings.muted?'关闭静音':'立即静音';
    $('inboxCount').textContent=form.hidden&&unread?unread+' 未读':'';
    if(!form.hidden){channelState();return}
    trayGuide();
    $('inboxReadAll').disabled=!unread;$('inboxClear').disabled=!items.some(x=>x.read_at);
    for(const b of $('inboxFilters').children)b.setAttribute('aria-pressed',String(category===b.dataset.kind));
    const list=$('inboxList'),rows=items.filter(selected),existing=new Map([...list.children].map(n=>[n.dataset.id,n]));
    let anchor=list.firstElementChild;
    for(const x of rows){
      let n=existing.get(x.id);
      if(!n||Number(n.dataset.seq)!==x.seq||n.classList.contains('unread')===!!x.read_at){
        n=row(x);n.dataset.seq=x.seq;list.insertBefore(n,anchor);
      }else{
        existing.delete(x.id);if(n!==anchor)list.insertBefore(n,anchor);n.querySelector('time').textContent=relative(x.created_at);
      }
      anchor=n.nextElementSibling;
    }
    for(const n of existing.values())n.remove();
    show('inboxEmpty',!rows.length);$('inboxEmpty').querySelector('p').textContent=category==='unread'?'已全部读完':'暂无'+(category==='all'?'':filters[category])+'通知';
  }
  function hideBanner(now=false){
    clearTimeout(hideTimer);clearTimeout(fadeTimer);activeBanner=null;
    const finish=()=>{show('inboxBanner',false);banner.classList.remove('leaving');banner.querySelector('strong').textContent='';banner.querySelector('p').textContent=''};
    if(now||reduced.matches||banner.hidden)return finish();
    banner.classList.add('leaving');fadeTimer=setTimeout(finish,190);
  }
  $('bannerHide').onclick=()=>hideBanner();$('bannerGo').onclick=run(()=>{if(activeBanner)return open(activeBanner)});
  function showBanner(x){
    hideBanner(true);activeBanner=x;symbol(banner.querySelector('i'),x);
    banner.querySelector('strong').textContent=x.title;banner.querySelector('p').textContent=x.body||'';
    show('inboxBanner');hideTimer=setTimeout(hideBanner,x.severity==='error'||x.category==='attention'?8000:5000);
  }
  function unlockSound(){
    try{
      audio??=new (window.AudioContext||window.webkitAudioContext)();
      if(audio.state==='suspended')audio.resume().catch(()=>{});
    }catch{}
  }
  document.addEventListener('pointerdown',()=>{if(snapshot?.settings.sound)unlockSound()},{passive:true});
  function feedback(x){
    const low=x.severity==='error'||x.type==='job.cancelled';
    if(snapshot.settings.vibrate&&navigator.vibrate)navigator.vibrate(low?[30,55,35]:20);
    if(!snapshot.settings.sound||audio?.state!=='running')return;
    for(const [i,hz] of (low?[330,247]:[660,988]).entries()){
      const oscillator=audio.createOscillator(),gain=audio.createGain(),start=audio.currentTime+i*.105;
      oscillator.frequency.value=hz;gain.gain.setValueAtTime(0,start);gain.gain.linearRampToValueAtTime(.048,start+.008);gain.gain.exponentialRampToValueAtTime(.0001,start+.19);
      oscillator.connect(gain).connect(audio.destination);oscillator.start(start);oscillator.stop(start+.2);
    }
  }
  async function browserAlert(x){
    const allowed=()=>enabled&&!$('app').hidden&&trayEnabled()&&
      (document.hidden||localStorage.hubForegroundNotify==='1'&&!sameThread(x));
    if(!allowed())return;
    const icon='/icon-192.png?v=17-tianshu',tag='hub-'+x.id;
    const options={body:x.body,tag,icon,badge:icon,data:{id:x.id},renotify:true,
      timestamp:Math.round((x.created_at||Date.now()/1000)*1000),
      requireInteraction:x.severity==='error'||x.category==='attention'};
    const showOnce=async()=>{
      if(!allowed()||shownTags.has(tag))return;
      const reg=await navigator.serviceWorker?.getRegistration();
      if(reg?.getNotifications&&(await reg.getNotifications({tag}).catch(()=>[])).length)return;
      if(!allowed()||shownTags.has(tag))return;
      shownTags.add(tag);if(shownTags.size>300)shownTags.delete(shownTags.values().next().value);
      try{
        if(reg?.showNotification)await reg.showNotification(x.title,options);
        else{const n=new Notification(x.title,options);n.onclick=()=>{window.focus();run(()=>open(x))();n.close()}}
      }catch(err){shownTags.delete(tag);throw err}
    };
    try{await (navigator.locks?navigator.locks.request(tag,showOnce):showOnce())}
    catch{}
  }
  const trayEnabled=()=>window.Notification?.permission==='granted'&&(localStorage.hubBrowserNotify==='1'||localStorage.hubPush==='1');
  const shownTags=new Set();
  function announce(x){
    if(x.read_at||x.dismissed||x.category==='relay')return;
    if(isVisible()&&sameThread(x)){
      sync('read',{id:x.id}).catch(()=>{});return;
    }
    if(x.silent||Date.now()/1000-x.created_at>90)return;
    if(isVisible()){
      if(!document.querySelector('dialog[open]'))showBanner(x);
      feedback(x);
    }
    browserAlert(x);
  }
  function apply(data,initial=false){
    if(!enabled||$('app').hidden||!Array.isArray(data.items))return;
    const items=data.items.filter(x=>!x.dismissed&&x.category!=='relay');
    const fresh=initial?[]:items.filter(x=>x.seq>seen).reverse();
    seen=Math.max(seen,data.seq);snapshot={...data,items,unread:items.filter(x=>!x.read_at).length};
    if(activeBanner&&(!snapshot.settings.enabled||!snapshot.items.some(x=>x.id===activeBanner.id&&!x.read_at)))hideBanner();
    draw();for(const x of fresh)announce(x);
  }
  async function sync(action='',payload){
    if(!enabled||$('app').hidden)return;
    const rev=++revision,session=epoch;
    const data=await api('notifications'+(action?'/'+action:''),payload);
    if(session!==epoch)return;
    if(rev!==revision||snapshot&&data.seq<snapshot.seq){if(action)refreshSoon();return}
    apply(data,!snapshot);
  }
  function refreshSoon(){clearTimeout(syncTimer);syncTimer=setTimeout(()=>sync().catch(()=>{}),100)}
  function connect(){
    if(feed||!enabled||!snapshot||$('app').hidden||!window.EventSource)return;
    const channel=feed=new EventSource('/api/notifications/stream?since='+seen);
    let opened=false;
    channel.onopen=()=>{if(opened&&feed===channel)refreshSoon();opened=true};
    channel.onmessage=e=>{
      if(feed!==channel||!snapshot)return;
      try{
        const x=JSON.parse(e.data);if(!(x.seq>seen))return;
        const items=[x,...snapshot.items.filter(r=>r.id!==x.id)].slice(0,300);
        apply({...snapshot,items,seq:x.seq,unread:items.filter(r=>!r.read_at&&!r.dismissed).length});
      }catch{refreshSoon()}
    };
    channel.addEventListener('sync',()=>{if(feed===channel)refreshSoon()});
    channel.onerror=()=>{if(feed===channel&&channel.readyState===EventSource.CLOSED){channel.close();feed=null}};
  }
  function reset(){
    enabled=false;epoch++;revision++;feed?.close();feed=null;connecting=null;seen=0;snapshot=null;
    clearTimeout(syncTimer);clearTimeout(noticeTimer);clearSecrets();form.reset();hideBanner(true);dialog.close();
    shownTags.clear();$('inboxList').replaceChildren();$('inboxNotice').textContent='';$('webhookState').textContent='';show('bell',false);badging(0);
  }
  function configure(available,desktop){
    fields.desktop.closest('label').hidden=!desktop;
    fields.desktop.disabled=!desktop;
    if(available===enabled)return;
    if(!available)return reset();
    enabled=true;show('bell');if(!$('app').hidden)resumeInbox();
  }
  async function refresh(){
    if(!enabled||$('app').hidden)return;
    if(!connecting)connecting=sync().then(connect).finally(()=>{connecting=null});
    return connecting;
  }
  const resumeInbox=()=>refresh().catch(()=>{});
  window.addEventListener('pagehide',()=>{feed?.close();feed=null});
  window.addEventListener('pageshow',e=>{if(e.persisted)resumeInbox()});
  async function open(x){
    if(!enabled||$('app').hidden)return;
    const session=epoch;hideBanner();
    if(voice||sending||current&&$('reply').value.trim()&&!sameThread(x)||[...document.querySelectorAll('dialog[open]')].some(n=>n!==dialog))return say('先完成当前操作，再打开通知');
    if(!x.read_at)await sync('read',{id:x.id});
    if(session!==epoch)return;
    const target=x.action||{};
    if(!['session','task'].includes(target.kind)){
      if(!dialog.open)openCenter();
      category='all';draw();
      const n=[...$('inboxList').children].find(n=>n.dataset.id===x.id);n?.scrollIntoView({block:'center'});if(n)enter(n);return;
    }
    if(sameThread(x)){dismiss(dialog);bottom();return}
    const [data,jobs]=await Promise.all([api('sessions?empty=1'),api('jobs')]);if(session!==epoch)return;
    const task=jobs.find(j=>j.id===(target.job_id||x.job_id));
    const sid=target.session_id||x.session_id||jobSid(task),engine=target.engine||x.engine||task?.engine;
    const found=data.items.find(item=>item.engine===engine&&item.sid===sid&&!item.indexOnly);
    if(!found&&(!task||task.sessionArchived))return say('记录暂不可用，可能已归档');
    dismiss(dialog);setTab(found?'sessions':'tasks');
    await openSaved({engine,sid,jobId:task?.id,key:found?.key},data.items,jobs);
  }
  async function launch(id){
    if(!testId(id))return false;
    if(!enabled||$('app').hidden){pendingId=id;return false}
    await refresh();
    const x=snapshot?.items.find(r=>r.id===id);
    if(!x){say('通知已移出或暂不可用');return false}
    await open(x);return true;
  }
  navigator.serviceWorker?.addEventListener('message',e=>{
    if(e.data?.type==='hub-notification'&&e.source?.scriptURL&&new URL(e.source.scriptURL).origin===location.origin)run(()=>launch(e.data.id))();
  });
  async function startInbox(){
    if(!enabled)return false;
    if(!pendingId){resumeInbox();return false}
    const id=pendingId;pendingId=null;history.replaceState(null,'','/');
    try{return await launch(id)}catch{return false}
  }
  function openCenter(){
    hideBanner(true);category='all';settingsMode(false);if(!dialog.open)dialog.showModal();draw();
  }
  $('bell').onclick=run(async()=>{openCenter();await refresh();draw()});
  $('inboxClose').onclick=()=>dismiss(dialog);
  dialog.onclose=()=>{clearSecrets();show('inboxNotice',false);dialog.classList.remove('leaving')};
  dialog.oncancel=e=>{e.preventDefault();if(!form.hidden)settingsMode(false);else dismiss(dialog)};
  dialog.onclick=e=>{if(e.target===dialog&&e.clientY<dialog.getBoundingClientRect().top)dismiss(dialog)};
  $('inboxReadAll').onclick=handle(()=>sync('read-all',{}));
  $('inboxClear').onclick=handle(()=>sync('clear-read',{}));
  $('inboxMute').onclick=handle(async()=>{const muted=!snapshot.settings.muted;await sync('settings',{muted});say(muted?'已静音，通知仍会保留':'已关闭立即静音')});
  function clearSecrets(){fields.webhook_url.value='';fields.webhook_token.value=''}
  function channelState(){
    const channels=snapshot?.channels||{};
    $('inboxChannelState').textContent=[['push','推送'],['desktop','桌面']].filter(([id])=>channels[id]&&(id!=='desktop'||!fields.desktop.disabled)).map(([id,name])=>name+'：'+channels[id]).join(' · ');
    $('webhookState').textContent=[snapshot?.settings.webhook_host,channels.webhook].filter(Boolean).join(' · ');
  }
  function trayGuide(){
    const supported=!!window.Notification&&window.isSecureContext;
    const granted=supported&&Notification.permission==='granted';
    const denied=supported&&Notification.permission==='denied';
    show('trayGuide',supported&&(!granted||localStorage.hubBrowserNotify!=='1'));
    show('trayEnable',!denied);
    $('trayTitle').textContent=denied?'系统通知已被阻止':'开启系统通知栏提醒';
    $('trayHint').textContent=denied?'请在浏览器网站设置中允许通知，再回到这里。':'同时尝试后台推送，锁屏可能显示摘要。';
  }
  window.addEventListener('focus',()=>{if(enabled&&dialog.open)trayGuide()});
  $('trayEnable').onclick=handle(async()=>{
    const session=epoch;
    try{await allowNotification()}finally{trayGuide()}
    if(!enabled||session!==epoch)return;
    localStorage.hubBrowserNotify='1';trayGuide();permission();
    try{
      await push(true);
      if(session===epoch)say('系统通知与后台推送已开启');
    }catch{
      if(session===epoch)say('当前浏览器或网络不支持锁屏推送，页面运行期间仍可收到系统通知');
    }finally{if(session===epoch)permission()}
  });
  function permission(){
    const supported=!!window.Notification&&window.isSecureContext;
    const value=supported?Notification.permission:'unsupported';
    const pushSupported=supported&&'serviceWorker' in navigator&&'PushManager' in window&&!!crypto.randomUUID;
    $('inboxPermission').textContent=({unsupported:'此环境不支持系统通知，请使用 HTTPS。',denied:'通知被阻止，请在浏览器网站设置中允许。',granted:'通知权限已允许。',default:'开启后，浏览器会请求通知权限。'})[value]+(pushSupported?'':' 此浏览器不支持后台推送；iPhone 可从主屏幕打开天枢。');
    fields.foreground.checked=localStorage.hubForegroundNotify==='1';
    fields.browser.checked=value==='granted'&&localStorage.hubBrowserNotify==='1';fields.browser.disabled=!supported||value==='denied';
    fields.push.checked=localStorage.hubPush==='1';fields.push.disabled=!fields.push.checked&&(!pushSupported||value==='denied');
  }
  function displayFields(){
    show('inboxHours',fields.dnd.checked);show('webhookFields',fields.webhook_enabled.checked);
    fields.webhook_url.required=fields.webhook_enabled.checked&&!snapshot?.settings.webhook_configured;
    fields.webhook_url.placeholder=snapshot?.settings.webhook_configured?'已保存 · 留空不更改':'https://…';
    $('webhookTest').disabled=!snapshot?.settings.webhook_enabled||!snapshot.settings.webhook_configured;
  }
  fields.webhook_enabled.onchange=fields.dnd.onchange=displayFields;
  function settingsMode(on){
    clearSecrets();show('inboxMain',!on);show('inboxForm',on);show('inboxBack',on);show('inboxSettings',!on);show('inboxMute',!on);show('inboxNotice',false);
    $('inboxTitle').textContent=on?'通知设置':'通知中心';dialog.scrollTop=0;
    if(on){
      const settings=snapshot.settings;
      for(const key of preferenceKeys)fields[key].checked=!!settings[key];
      for(const key of ['dnd_start','dnd_end','webhook_kind'])fields[key].value=settings[key];
      for(const b of fields.webhook_types)b.checked=settings.webhook_types.includes(b.value);
      permission();displayFields();
    }
    draw();
  }
  $('inboxSettings').onclick=handle(async()=>{if(!snapshot)await refresh();if(snapshot)settingsMode(true)});
  $('inboxBack').onclick=()=>settingsMode(false);
  async function allowNotification(){
    if(Notification.permission!=='granted'&&await Notification.requestPermission()!=='granted')throw Error('未获得通知权限');
  }
  fields.foreground.onchange=()=>{localStorage.hubForegroundNotify=fields.foreground.checked?'1':'0'};
  fields.browser.onchange=handle(async()=>{
    try{if(fields.browser.checked)await allowNotification();localStorage.hubBrowserNotify=fields.browser.checked?'1':'0'}
    finally{permission()}
  });
  async function push(on){
    const session=epoch;
    if(on)await allowNotification();
    const device_id=deviceId();
    const reg=await navigator.serviceWorker?.getRegistration();
    if(on&&!reg?.pushManager)throw Error('推送服务尚未就绪，请刷新页面后重试');
    let subscription=await reg?.pushManager?.getSubscription();
    if(on){
      const {publicKey}=await api('notifications/vapid-key');
      const key=Uint8Array.from(atob(publicKey.replace(/-/g,'+').replace(/_/g,'/')),c=>c.charCodeAt(0));
      subscription??=await reg.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:key});
      try{
        if(session!==epoch||!enabled)throw Error('设备已锁定');
        await api('notifications/push/subscribe',{device_id,subscription:subscription.toJSON()});
        if(session!==epoch||!enabled)throw Error('设备已锁定');
      }
      catch(err){await subscription.unsubscribe().catch(()=>{});throw err}
    }else{
      await api('notifications/push/unsubscribe',{device_id});
      if(subscription)await subscription.unsubscribe().catch(()=>{});
    }
    localStorage.hubPush=on?'1':'0';
  }
  fields.push.onchange=handle(async()=>{
    try{const on=fields.push.checked;await push(on);say(on?'本设备已订阅后台推送':'已关闭本设备后台推送')}
    finally{permission()}
  });
  fields.sound.onchange=()=>{if(fields.sound.checked)unlockSound()};
  $('webhookTest').onclick=handle(async()=>{await api('notifications/webhook/test',{});say('已提交测试，请稍后查看通道状态');setTimeout(refreshSoon,5500)});
  form.onsubmit=async e=>{
    e.preventDefault();if($('inboxSave').disabled)return;
    const patch={};for(const key of preferenceKeys)if(!fields[key].disabled)patch[key]=fields[key].checked;
    for(const key of ['dnd_start','dnd_end','webhook_kind'])patch[key]=fields[key].value;
    patch.webhook_types=[...fields.webhook_types].filter(x=>x.checked).map(x=>x.value);
    if(patch.webhook_enabled&&!patch.webhook_types.length)return say('请至少选择一类外部通知');
    if(patch.webhook_enabled)for(const key of ['webhook_url','webhook_token'])if(fields[key].value.trim())patch[key]=fields[key].value.trim();
    $('inboxSave').disabled=true;
    try{await sync('settings',patch);settingsMode(false);say('已保存通知设置')}
    catch(err){say(err.message)}finally{$('inboxSave').disabled=false}
  };
  async function unsubscribeOnLock(){
    if(!enabled||localStorage.hubPush!=='1')return;
    const device_id=deviceId();
    try{await api('notifications/push/unsubscribe',{device_id})}catch{}
    localStorage.hubPush='0';
    try{const reg=await navigator.serviceWorker?.getRegistration();const sub=await reg?.pushManager?.getSubscription();if(sub)sub.unsubscribe().catch(()=>{})}catch{}
  }
  return {configure,reset,unsubscribeOnLock,start:startInbox,resume:resumeInbox,fallback(){if(enabled&&(!feed||feed.readyState!==EventSource.OPEN))resumeInbox()}};
})();

async function start(){
  await monitor();projects=await api('projects');show('lock',false);show('app');
  if(await inbox.start())return;
  let saved;
  try{saved=JSON.parse(localStorage.lastSession||'null')}catch{forget()}
  if(!saved&&localStorage.lastJob)saved={jobId:localStorage.lastJob};
  if(!saved)return home('sessions');
  setTab(saved.tab==='tasks'?'tasks':'sessions');
  const [sessions,jobs]=await Promise.all([api('sessions'),api('jobs')]);
  if(!sessions.ready&&saved.key&&!sessions.items.some(x=>x.key===saved.key)){
    $('info').textContent='正在恢复会话…';const rev=version;
    setTimeout(()=>{if(rev===version)run(start)()},1800);return;
  }
  await openSaved(saved,sessions.items,jobs);
}
let ticking=false,lastResume=0;
async function tick(){
  if(ticking||$('app').hidden||document.hidden)return;
  ticking=true;
  try{
    await monitor();
    if($('app').hidden||document.hidden)return;
    inbox.fallback();
    if(stream?.readyState===EventSource.CLOSED&&turns.length)connect(turns.at(-1));
    if(deleteDialog.open||deleting||$('inbox').open)return;
    if(!current&&!$('drawer').open&&(tab==='relay'||!$('list').contains(document.activeElement)))await refresh();
    else if(current&&stream){
      if(backgroundTasks.length||$('backgroundDialog').open)await loadJobs();
    }else if(current&&!sending&&!$('drawer').open&&!threadSync&&Date.now()-lastSync>1500){
      const rev=version,jobs=await loadJobs();if(rev!==version||stream||sending)return;
      if(jobs.some(j=>foreground(j)&&sameSession(current,j))||(!historyKey&&jobSid(job)))await syncThread(jobs);
    }
  }catch{$('stats').textContent='主机连接中断，恢复网络后自动重连'}
  finally{ticking=false}
}
setInterval(tick,12000);
function resume(){
  if(document.hidden||$('app').hidden||deleteDialog.open||deleting||Date.now()-lastResume<600)return;
  lastResume=Date.now();inbox.resume();
  if($('inbox').open)return;
  if(tab==='studio'&&!current){run(refreshStudio)();return}
  if(tab==='relay'&&!current){run(refreshRelay)();return}
  if(!current||sending||$('drawer').open){tick();return}
  if(stream?.readyState===EventSource.CLOSED&&turns.length)connect(turns.at(-1));
  if(stream?.readyState===EventSource.OPEN&&historyKey){
    if(backgroundTasks.length||$('backgroundDialog').open)run(loadJobs)();
  }else if(Date.now()-lastSync>1500)run(syncThread)();
}
window.addEventListener('online',resume);window.addEventListener('focus',resume);document.addEventListener('visibilitychange',resume);

if('serviceWorker' in navigator)navigator.serviceWorker.register('/sw.js',{updateViaCache:'none'}).catch(()=>{});
api('unlocked').then(r=>r.ok?start():lock()).catch(e=>{lock();$('bad').textContent=e.message});
