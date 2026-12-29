import {classes,colors,palette,DEFAULT_OPACITY,MASK_BACKGROUND} from './paint.js'
const $=id=>document.getElementById(id)
const names=Object.fromEntries(classes.map(([id,name])=>[id,name]))
names[254]='待判'
const confidence={high:'高',medium:'中',low:'低'}
const codeName=(code,reason)=>code===255?(reason===2?'忽略 · 云':'忽略 · 阴影'):names[code]+(reason===1?' · 阴影':'')
const clamp=(x,low,high)=>Math.max(low,Math.min(x,high))

export function reviewProposal({b,layout,action,esc,fmt,icon,close,notify,revision,setView,tip,flush},proposal,ids){
  if(!proposal || ids.length!==b.labels.length)throw Error('候选与当前图块网格不一致。')
  const list=proposal.regions.map(r=>({...r,original:r.class_id,originalReason:r.reason,
    included:r.class_id<=5&&r.confidence!=='low',available:0}))
  // Remember only review decisions, keyed by the opaque run id. A reopened review always
  // requires a new confirmation, and eligibility is recomputed from the current pixels.
  const key='geolabel.review.'+proposal.run_id
  let resumed=false
  try{
    const saved=JSON.parse(sessionStorage.getItem(key))
    if(Array.isArray(saved)&&saved.length===list.length){
      for(const [i,row] of saved.entries()){
        if(!Array.isArray(row))continue
        const [c,reason,included]=row
        if(!Number.isInteger(c)||!Number.isInteger(reason)||typeof included!=='boolean')continue
        if(!((c>=0&&c<=5&&[0,1].includes(reason))||(c===254&&reason===0)||(c===255&&[1,2].includes(reason))))continue
        Object.assign(list[i],{class_id:c,reason,included:c!==254&&included})
        resumed=true
      }
    }
  }catch{}
  const {w,h}=b
  const open=new Uint8Array(ids.length)
  for(let i=0;i<ids.length;i++){
    const id=ids[i]
    if(id>list.length||!!id!==!!b.valid[i])throw Error('候选编号或有效范围与底图不匹配。')
    if(id && b.labels[i]===254){open[i]=1;list[id-1].available++}
  }
  const editable=list.filter(r=>r.available)
  const rank=r=>r.class_id===254?0:r.confidence==='low'?1:r.confidence==='medium'?2:3
  const order=editable.slice().sort((a,b)=>rank(a)-rank(b))
  let focus=order[0]||list[0],show='labels',opacity=DEFAULT_OPACITY/100
  const legend=Object.entries(names).map(([id,name])=>`<span><i style="--color:${colors[id]}" class="dot"></i>${name}</span>`).join('')
  const stale=revision()!==proposal.source_revision
  const options=classes.slice(0,6).map(([id,name])=>`<option value="${id}:0">${id} · ${name}</option>`).join('')
  const shadows=classes.slice(0,6).map(([id,name])=>`<option value="${id}:1">${id} · ${name}（可判阴影）</option>`).join('')
  const title='整图候选复核'
  layout('review',title,`${b.meta.id} · ${proposal.model} · ${list.length} 区 · 仅填未标像元`,
    `<div class="reviewGrid"><div class="reviewMain">
     <div class="vRow"><div class="segment" id="vLayers"><button data-layer="raw">原图</button><button class="on" data-layer="labels">候选</button><button data-layer="solid" title="不混合底图，深色区域不可写入">纯色</button><button data-layer="checked">仅勾选</button></div>
     <span class="spacer"></span><input id="vOpacity" type="range" min="0" max="100" value="${DEFAULT_OPACITY}" aria-label="候选不透明度" title="候选不透明度">
     <button id="vFit" class="icon flat" title="适应画布">${icon('maximize')}</button></div>
     <div class="reviewViewport"><canvas id="vMap" aria-label="候选复核图，单击区域查看和改判"></canvas><span id="vHover">单击选区 · 滚轮缩放 · 拖动平移</span></div>
     <div class="vLegend">${legend}</div></div>
     <div class="reviewSide">
       <div class="vRow"><b>逐区复核</b><span class="spacer"></span><button class="icon flat" id="vPrev" title="上一区">${icon('chevron-left')}</button>
       <button class="icon flat" id="vNext" title="下一区">${icon('chevron-right')}</button></div>
       <div id="vRegion"></div>
       <label class="vRow">改判为<select id="vClass"><option value="254:0">待判 · 不写入</option>${options}<optgroup label="可判读阴影">${shadows}</optgroup><option value="255:1">忽略 · 阴影</option><option value="255:2">忽略 · 云</option></select></label>
       <label class="consent"><input type="checkbox" id="vInclude">勾选本区，纳入本次写入</label>
       <div class="vBulk"><button id="vHigh">仅高把握</button><button id="vSix">全选六类</button><button id="vNone">清空勾选</button></div>
       <div class="vRow"><b>分区索引</b><span class="vHint">有色底为已勾选</span></div>
       <div id="vIndex"></div>
       <div id="vSummary" class="vHint"></div>
       <p class="vHint">默认勾选高、中把握的六类区域。等级是模型自评，不是准确率。白色斜线为待判区，需人工改判或留空。</p>
     </div></div>`,
    `<div class="vTotal"><b id="vSelection"></b><label class="consent"><input type="checkbox" id="vReviewed">我已核对所勾选区域</label></div>
      <span class="spacer"></span>${action('稍后复核','vLater')}${action('确认写入','vApply',true,'check')}`)
  $('vSummary').textContent=proposal.summary?('复核提示：'+proposal.summary):''
  if(!editable.length)notify('所有有效像元均已有标签，不会覆盖已有标注。')
  else if(stale)notify('这是较早版本的候选。已按当前草稿重新排除已标像元，不会覆盖后续修改。')
  else if(resumed)notify('已恢复此标签页的勾选和改判，请再次核对后写入。')
  const canvas=$('vMap'),ctx=canvas.getContext('2d')
  const layer=document.createElement('canvas');layer.width=w;layer.height=h
  const lc=layer.getContext('2d'),pixels=lc.createImageData(w,h)
  const edges=new Uint8Array(ids.length)
  for(let i=0;i<ids.length;i++){
    const r=ids[i]
    if(i%w===0||i%w===w-1||ids[i-1]!==r||ids[i+1]!==r||ids[i-w]!==r||ids[i+w]!==r)edges[i]=1
  }
  let z=1,ox=0,oy=0,drag=null
  function masks(){
    const data=pixels.data
    for(let i=0;i<ids.length;i++){
      const k=i*4,r=list[ids[i]-1]
      if(!r||!open[i]||(show==='checked'&&!r.included)){data[k+3]=0;continue}
      const highlight=focus===r&&edges[i]
      const color=highlight?palette[254]:palette[r.class_id]
      data[k]=color[0];data[k+1]=color[1];data[k+2]=color[2]
      const strength=show==='solid'?1:opacity
      const hatch=r.class_id===254?((Math.floor(i/w)+i%w)%10<3 ? .94 : .08):1
      data[k+3]=highlight?255:Math.round(strength*255*(edges[i]?1.25:hatch))
    }
    lc.putImageData(pixels,0,0)
    draw()
  }
  function draw(){
    const rw=canvas.clientWidth,rh=canvas.clientHeight
    if(!rw||!rh)return
    const dpr=Math.min(2,devicePixelRatio||1)
    canvas.width=Math.round(rw*dpr);canvas.height=Math.round(rh*dpr)
    const scale=Math.min(rw/w,rh/h)*z
    ctx.setTransform(dpr*scale,0,0,dpr*scale,dpr*(rw/2+ox-w*scale/2),dpr*(rh/2+oy-h*scale/2))
    if(show==='solid'){ctx.fillStyle=MASK_BACKGROUND;ctx.fillRect(0,0,w,h)}
    else {ctx.imageSmoothingEnabled=scale<2;ctx.drawImage(b.picture,0,0,w,h)}
    ctx.imageSmoothingEnabled=false
    if(show!=='raw')ctx.drawImage(layer,0,0)
  }
  function under(e){
    const rw=canvas.clientWidth,rh=canvas.clientHeight,s=Math.min(rw/w,rh/h)*z
    const x=Math.floor((e.offsetX-rw/2-ox)/s+w/2),y=Math.floor((e.offsetY-rh/2-oy)/s+h/2)
    if(x<0||x>=w||y<0||y>=h)return
    return list[ids[y*w+x]-1]
  }
  canvas.onwheel=e=>{
    e.preventDefault()
    const next=clamp(z*Math.exp(-e.deltaY*.0015),1,12)
    const ax=e.offsetX-canvas.clientWidth/2,ay=e.offsetY-canvas.clientHeight/2
    ox=next===1?0:ax-(ax-ox)*next/z;oy=next===1?0:ay-(ay-oy)*next/z;z=next;draw()
  }
  canvas.onpointerdown=e=>{
    drag={x:e.clientX,y:e.clientY,ox,oy,moved:false}
    canvas.setPointerCapture(e.pointerId)
  }
  canvas.onpointermove=e=>{
    if(drag){
      const dx=e.clientX-drag.x,dy=e.clientY-drag.y
      if(Math.hypot(dx,dy)>4)drag.moved=true
      if(drag.moved){ox=drag.ox+dx;oy=drag.oy+dy;draw()}
    }
    const r=under(e)
    $('vHover').textContent=r?`#${r.id}　${codeName(r.class_id,r.reason)} · ${r.available?fmt(r.available)+' px 可写':'已标 · 已保护'}`:'单击选区 · 滚轮缩放 · 拖动平移'
  }
  canvas.onpointerup=e=>{if(drag&&!drag.moved&&under(e)){focus=under(e);refresh()}drag=null}
  canvas.onpointercancel=()=>drag=null
  $('vFit').onclick=()=>{ox=oy=0;z=1;draw()}
  $('vOpacity').oninput=e=>{opacity=e.target.value/100;masks()}
  for(const el of document.querySelectorAll('#vLayers button'))el.onclick=()=>{
    show=el.dataset.layer
    $('vOpacity').disabled=show==='raw'||show==='solid'
    for(const item of document.querySelectorAll('#vLayers button'))item.classList.toggle('on',item===el)
    masks()
  }
  function refresh(changed=false){
    if(changed){
      $('vReviewed').checked=false
      try{sessionStorage.setItem(key,JSON.stringify(list.map(r=>[r.class_id,r.reason,r.included])))}
      catch{notify('浏览器无法暂存勾选状态，请在关闭复核窗口前完成写入。',true)}
    }
    const selected=editable.filter(r=>r.included&&r.class_id!==254)
    const n=selected.reduce((sum,r)=>sum+r.available,0)
    $('vSelection').textContent=`已选 ${selected.length} 区 · ${fmt(n)} px`
    $('vApply').disabled=!n||!$('vReviewed').checked
    $('vReviewed').disabled=!n
    $('vRegion').innerHTML=`<div class="vRow"><strong>#${focus.id}</strong><span class="vBadge">${confidence[focus.confidence]}把握</span><span class="spacer"></span>${fmt(focus.available)} px</div>
      <div class="vHint">原建议：${codeName(focus.original,focus.originalReason)}${focus.available?'':' · 均已标注'}</div>`
    $('vClass').value=focus.class_id+':'+focus.reason
    $('vClass').disabled=!focus.available
    $('vInclude').checked=focus.included && !!focus.available
    $('vInclude').disabled=focus.class_id===254||!focus.available
    $('vPrev').disabled=$('vNext').disabled=!editable.length
    for(const el of $('vIndex').children){
      const r=list[+el.dataset.region-1]
      el.style.setProperty('--region',colors[r.class_id])
      el.classList.toggle('chosen',r.included&&!!r.available)
      el.classList.toggle('focus',r===focus)
      el.title=`#${r.id} · ${codeName(r.class_id,r.reason)} · ${confidence[r.confidence]}把握`
      el.disabled=!r.available
    }
    const active=$('vIndex').querySelector('.focus')
    if(active){
      const box=$('vIndex')
      if(active.offsetTop<box.scrollTop||active.offsetTop+active.offsetHeight>box.scrollTop+box.clientHeight)
        box.scrollTop=active.offsetTop-box.clientHeight/2
    }
    masks()
  }
  $('vIndex').innerHTML=list.map(r=>`<button data-region="${r.id}">${r.id}</button>`).join('')
  $('vIndex').onclick=e=>{if(e.target.dataset.region){focus=list[+e.target.dataset.region-1];refresh()}}
  function step(direction){
    focus=order[(order.indexOf(focus)+direction+order.length)%order.length]
    refresh()
  }
  $('vNext').onclick=()=>step(1);$('vPrev').onclick=()=>step(-1)
  $('vClass').onchange=e=>{
    const [label,reason]=e.target.value.split(':').map(Number)
    focus.class_id=label;focus.reason=reason;focus.included=label!==254
    refresh(true)
  }
  $('vInclude').onchange=e=>{focus.included=e.target.checked;refresh(true)}
  $('vHigh').onclick=()=>{for(const r of editable)r.included=r.class_id<=5&&r.confidence==='high';refresh(true)}
  $('vSix').onclick=()=>{for(const r of editable)r.included=r.class_id<=5;refresh(true)}
  $('vNone').onclick=()=>{for(const r of editable)r.included=false;refresh(true)}
  $('vReviewed').onchange=()=>refresh()
  $('vLater').onclick=()=>{close();tip('候选已存本机；未提交的勾选和改判仅在当前浏览器标签页暂存。')}
  $('vApply').onclick=async()=>{
    if(!$('vReviewed').checked)return
    const before=b.snapshot(),counts=new Uint32Array(list.length+1)
    let changed=0
    for(let i=0;i<ids.length;i++){
      const r=list[ids[i]-1]
      if(!r?.included||r.class_id===254||b.labels[i]!==254||!b.valid[i])continue
      b.labels[i]=r.class_id;b.reasons[i]=r.reason;counts[r.id]++;changed++
    }
    if(!changed){notify('没有可写入的空白像元，未更改任何标签。');return}
    const accepted=list.filter(r=>counts[r.id]>0).map(r=>({
      id:r.id,original:r.original,original_reason:r.originalReason,confidence:r.confidence,
      class_id:r.class_id,reason:r.reason,pixels:counts[r.id]
    }))
    const {provider,model,run_id,protocol,source_revision,prompt_sha256,regions_sha256,generated_at,target}=proposal
    b.document.history.push({type:'region_review',provider,model,run_id,protocol,source_revision,prompt_sha256,
      regions_sha256,generated_at,target,accepted,changed_pixels:changed,reviewed_at:new Date().toISOString(),
      reviewed_by:b.document.annotator,protected:true})
    try{sessionStorage.removeItem(key)}catch{}
    b.showGaps=false;b.commit(before);setView('overlay');close()
    try{await flush();tip(`已写入 ${accepted.length} 个区域，${fmt(changed)} 个像元。Ctrl+Z 可撤销。`)}
    catch(e){tip(e.message)}
  }
  refresh()
  const observer=new ResizeObserver(draw)
  observer.observe(canvas)
  $('visionWindow').addEventListener('close',()=>observer.disconnect(),{once:true})
}
