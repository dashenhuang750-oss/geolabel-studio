import {coordinates} from './coordinates.js'
import {Board,classes,tools,DEFAULT_OPACITY,colors} from './paint.js'
import {visionStudio} from './vision.js'
import {gridWorkspace} from './grids.js'
import {configureImport} from './grid-import.js'
const $=id=>document.getElementById(id), $$=sel=>[...document.querySelectorAll(sel)]
const icon=(name,cls='')=>`<svg class="i ${cls}" aria-hidden="true"><use href="/static/icons.svg#${name}"></use></svg>`
const esc=v=>String(v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))
const fmt=n=>n.toLocaleString('en-US'), integer=n=>Number.parseInt(n,10)
const cls=id=>classes.find(c=>c[0]===id)
const fraction=(n,total)=>n===total?'100%':n===0?'0%':Math.min(99.99,Math.max(.01,Math.round(n*10000/total)/100))+'%'
const actorKey='geolabel.actor'
let user=localStorage.getItem(actorKey)||'A',tiles=[],model={},revision=0,stats=[],dirty=false
let gridCatalog=[],gridApi=false,geoApi=false,sourceInvalid=0
let busy=true,saving=null,saveTimer,editId=0,toastTimer,pointType='pos',query=0,thinking=false,guessName='',modalExit=null
const b=new Board($('canvas'),{hover,view,issue,point,fill,changed,tip,locked:()=>busy,undoState,inspect:p=>geoUI.inspect(p)})
const tileUrl=(suffix='')=>`/api/tile/${encodeURIComponent(b.meta.id)}${suffix}?actor=${encodeURIComponent(user)}`
function bytes(a){
  let s=''
  for(let i=0;i<a.length;i+=16384)s+=String.fromCharCode(...a.subarray(i,i+16384))
  return btoa(s)
}
function decode(s){
  const str=atob(s),a=new Uint8Array(str.length)
  for(let i=0;i<str.length;i++)a[i]=str.charCodeAt(i)
  return a
}
async function api(url,body,method=body?'POST':'GET'){
  const headers={'X-GeoLabel':'1'}
  const options={method,headers}
  if(body instanceof FormData)options.body=body
  else if(body){headers['Content-Type']='application/json';options.body=JSON.stringify(body)}
  let response
  try{response=await fetch(url,options)}catch{throw Error('无法连接本机服务，请确认启动窗口仍在运行。')}
  const result=await response.json().catch(()=>null)
  if(!response.ok||!result)throw Error(result?.error||'本机请求失败，请检查文件或服务日志。')
  return result
}
function tip(text){
  clearTimeout(toastTimer);$('toast').hidden=false;$('toast').textContent=text
  toastTimer=setTimeout(()=>$('toast').hidden=true,3300)
}
function message(title,html,actions=[],width=480){
  if($('modal').open)closeDialog()
  $('modal').style.width=`min(${width}px,94vw)`
  $('modal').querySelector('h2').textContent=title
  $('content').innerHTML=html;$('actions').replaceChildren();$('dialogError').hidden=true
  for(const [label,action,style] of actions.length?actions:[['知道了',null,'primary']]){
    const el=document.createElement('button');el.textContent=label;el.className=style||''
    el.onclick=async()=>{
      el.disabled=true;$('dialogError').hidden=true
      try{if(action)await action();else closeDialog()}
      catch(e){$('dialogError').textContent=e.message;$('dialogError').hidden=false}
      finally{el.disabled=false}
    }
    $('actions').append(el)
  }
  $('modal').showModal();$('modal').scrollTop=0
}
function closeDialog(){
  $('modal').close()
  if(modalExit){modalExit();modalExit=null}
}
$('close').onclick=closeDialog
$('modal').oncancel=e=>{e.preventDefault();closeDialog()}
function safe(action){return async(...args)=>{try{await action(...args)}catch(e){tip(e.message)}}}
function saved(text='已存本机',bad=false) {
  $('save').querySelector('span').textContent=text;$('save').classList.toggle('bad',bad)
}
function payload(){
  return {revision,labels:bytes(b.labels),reasons:bytes(b.reasons),state:b.document}
}
// A single writer owns the whole drain, not just one HTTP request. All callers wait
// for the last edit, including edits made while an earlier save was in flight.
async function drainEdits(){
  while(dirty && b.document){
    const stamp=editId
    saved('保存中…')
    const r=await api(tileUrl(),payload(),'PUT')
    revision=r.revision;dirty=editId!==stamp
    const tile=tiles.find(m=>m.id===b.meta.id)
    if(tile){tile.pending=r.pending;tile.revision=revision}
    saved(dirty?'待保存':'已存本机');updateRevision()
    gridUI.savedState(revision,r.pending,b.document.issues.filter(it=>!it.resolved).length,
      b.labels.length-stats[254]-stats[255])
  }
}
function flush(){
  clearTimeout(saveTimer)
  if(saving)return saving
  if(!dirty || !b.document)return Promise.resolve()
  saving=drainEdits().catch(e=>{
    saved('保存失败',true);throw e
  }).finally(()=>{saving=null})
  return saving
}
function changed(){
  dirty=true;editId++;saved('待保存');gridUI.stopAuto();gridUI.nav()
  clearTimeout(saveTimer);saveTimer=setTimeout(safe(flush),450)
  updateStats();listIssues();undoState();updateRevision()
}
function updateRevision(){
  $('caption').querySelector('span').textContent=b.document.language?'图文标注 · 已填':'图文标注'
  $('revision').textContent=`${b.document.version} · r${revision}`
}
function undoState(){
  $('undo').disabled=!b.frames.length&&!b.prompts.length&&!b.vertices.length
  $('redo').disabled=!b.future.length||!!(b.prompts.length+b.vertices.length)
}
function updateStats(){
  stats=new Uint32Array(256)
  for(const v of b.labels)stats[v]++
  // Source NoData is locked, not work completed by the annotator. Manual ignore still counts.
  const total=b.labels.length-sourceInvalid,pending=stats[254],ignored=stats[255]-sourceInvalid
  $('pct').textContent=fraction(total-pending,total)
  $('remaining').textContent=fmt(pending);$('ignored').textContent=fmt(ignored)
  $('sourceCount').hidden=!sourceInvalid
  $('sourceCount').textContent='源无效 '+fmt(sourceInvalid)+' px · 不计进度'
  $('done').textContent=fmt(total-pending-ignored)
  $('progress').innerHTML=classes.map(([id,name,c])=>{
    const count=id===255?ignored:stats[id]
    return `<i title="${name} · ${fmt(count)} px" style="--color:${c};width:${count*100/total}%"></i>`
  }).join('')
  const tile=tiles.find(m=>m.id===b.meta.id)
  if(tile){tile.pending=pending;tile.valid_count=total}
  const active=document.querySelector('.tile.on .progressText')
  if(active)active.textContent=fraction(total-pending,total)
}
function listTiles(){
  const term=$('filter').value.toLowerCase(),items=tiles.filter(m=>(m.id+' '+m.title).toLowerCase().includes(term))
  $('total').textContent=tiles.length+gridCatalog.length
  $('tiles').innerHTML=gridUI.renderEntries(gridCatalog,term)+items.map(m=>{
    const on=m.id===b.meta?.id
    const valid=m.valid_count??m.width*m.height
    const pct=m.pending===null?'0%':fraction(valid-m.pending,valid)
    return `<button class="tile ${on?'on':''}" data-id="${esc(m.id)}" title="${esc(m.id+' · '+m.title)}">
      <img src="/api/tile/${encodeURIComponent(m.id)}/rgb?thumb" loading="lazy" alt=""><div><b>${esc(m.id)}</b>
      <small>${esc(m.title)} · <span class="progressText">${pct}</span></small></div>${on?icon('circle-dot'):pct==='100%'?icon('circle-check-big'):''}</button>`
  }).join('')||'<div class="empty">没有匹配的影像</div>'
  for(const el of $$('.tile[data-id]'))el.onclick=()=>{if(el.dataset.id!==b.meta?.id)leave(()=>openTile(el.dataset.id))}
  for(const el of $$('.gridTile'))el.onclick=()=>leave(()=>gridUI.show(el.dataset.grid))
  document.querySelector('.tile.on')?.scrollIntoView({block:'nearest'})
}
function leave(action){
  if(busy||b.drag)return
  gridUI.stopAuto()
  if(b.prompts.length||b.vertices.length) {
    message('还有未提交的操作','当前候选或多边形尚未写入。放弃这次操作并继续？已保存的标注不受影响。',[
      ['返回画布'],['放弃并继续',()=>{closeDialog();discard();return safe(action)()},'primary']])
  } else safe(action)()
}
function setEmptyWorkspace(empty){
  $('welcome').hidden=!empty
  for(const el of $$('#tools button,#classes button,.canvasBar button,#undo,#redo,#check,#compare,#flag,#save,#prelabel,#export,#caption,#reason,#protect')){
    el.disabled=empty
  }
  $('north').hidden=$('scale').hidden=empty
  if(empty){
    saved('本机工作区')
    $('sceneLabel').textContent='尚未导入影像'
    $('toolTitle').textContent='开始标注'
    $('toolOptions').innerHTML='<p>先在顶部选择自己的标注员代号。导入后，选择左边的地物类别，再用画笔、多边形或 AI 分割标注。</p>'
    $('tiles').innerHTML='<div class="empty">还没有影像</div>'
    $('author').querySelector('span').textContent='标注员 '+user
  }
}
async function openTile(id,actor=user){
  if(b.drag)return
  busy=true;$('loading').hidden=false;gridUI.stopAuto()
  try{
    await flush()
    const info=await api('/api/studio?actor='+encodeURIComponent(actor)+'&locate='+encodeURIComponent(id||''))
    gridApi=info.grid_api===1;gridCatalog=info.grids||[]
    geoApi=info.geo_api===1
    $('gridUpgrade').hidden=gridApi&&geoApi
    if(!gridApi)info.tiles=info.tiles.filter(m=>!m.grid_id)
    const chosen=info.located?{id}:info.tiles.find(m=>m.id===id)||info.tiles[0]||
      (gridCatalog.length?{id:gridCatalog[0].first_id}:null)
    if(!chosen){
      model=info.model;tiles=[];setEmptyWorkspace(true);geoUI.reset(geoApi);return
    }
    const url='/api/tile/'+encodeURIComponent(chosen.id)
    const img=new Image();img.src=url+'/rgb'
    const gid=info.located||(!info.tiles.length?gridCatalog[0]?.id:null)
    const [r,,gridData]=await Promise.all([api(url+'?actor='+encodeURIComponent(actor)),img.decode(),
      gid?api('/api/grids/'+encodeURIComponent(gid)+'?actor='+encodeURIComponent(actor)):null])
    model=info.model;tiles=info.tiles;user=actor
    revision=r.revision;dirty=false;query++;thinking=false
    $('resumeReview').hidden=!r.has_candidate
    setEmptyWorkspace(false)
    b.load(r.meta,img,decode(r.labels),decode(r.reasons),decode(r.valid),r.state)
    geoUI.reset(geoApi)
    sourceInvalid=0;for(const value of b.valid)if(!value)sourceInvalid++
    localStorage.setItem(actorKey,user);localStorage.setItem('geolabel.last.'+user,r.meta.id)
    $('author').querySelector('span').textContent='标注员 '+user
    $('sceneLabel').innerHTML=`${esc(r.meta.id)}<span>${r.meta.practice?'练习影像':'原网格'} · ${b.w} × ${b.h}</span>`
    $('crs').textContent=r.meta.crs
    const unit=distanceUnit()
    $('resolution').textContent=`${r.meta.grid[1].toPrecision(4)} ${unit}/px　·　${r.meta.count} 波段`
    gridUI.attach(gridData)
    $('filter').value='';listTiles();updateStats();updateRevision();saved();listIssues()
    selectTool(model.ready?b.tool:b.tool==='ai'?'polygon':b.tool);selectClass(b.active)
    hover(null);undoState();setView('overlay')
    if(window.innerWidth<=920)$('left').parentElement.classList.add('noLeft','noRight')
  }catch(e){
    if(!b.meta){$('loading').hidden=true;message('无法打开工作区',esc(e.message),[['重试',()=>location.reload(),'primary']])}
    else throw e
  }finally{busy=false;$('loading').hidden=true}
}
function distanceUnit(){
  return ({metre:'m',meter:'m',degree:'°'})[b.meta.units]||b.meta.units||'单位'
}
function view(z){
  geoUI.draw()
  $('zoom').textContent=Math.round(z*100)+'%'
  const k=80*b.meta.grid[1]/z,m=Math.pow(10,Math.floor(Math.log10(k))),n=[1,2,5,10].reduce((a,x)=>Math.abs(x-k/m)<Math.abs(a-k/m)?x:a)*m
  $('scale').style.width=n/b.meta.grid[1]*z+'px';$('scale').textContent=Number(n.toPrecision(3))+' '+distanceUnit()
}
function hover(p){
  geoUI.hover(p)
  const x=Math.floor(p?.x),y=Math.floor(p?.y)
  if(!p||x<0||y<0||x>=b.w||y>=b.h){
    $('geo').lastElementChild.textContent='列 —　行 —';$('coords').textContent='X —　Y —';$('hover').textContent='';return
  }
  const [x0,dx,,y0,,dy]=b.meta.grid,dec=distanceUnit()==='°'?6:2
  $('geo').lastElementChild.textContent=`列 ${x}　行 ${y}`
  $('coords').textContent=`X ${(x0+(x+.5)*dx).toFixed(dec)}　Y ${(y0+(y+.5)*dy).toFixed(dec)}`
  const i=y*b.w+x
  $('hover').textContent=!b.valid[i]?'NoData':(cls(b.labels[i])?.[1]||'未标注')
}
function selectClass(id){
  b.active=id
  for(const el of $$('.cls')){el.classList.toggle('on',+el.dataset.id===id);el.setAttribute('aria-pressed',+el.dataset.id===id)}
  const attrs=id===255?[[4,'证据不足'],[1,'阴影'],[2,'云遮挡'],[3,'缺测']]:[[0,'正常'],[1,'可判阴影']]
  if(id===3)attrs.push([5,'屋顶'],[6,'道路'],[7,'桥面'],[8,'铺装'])
  $('reason').innerHTML=attrs.map(([v,name])=>`<option value="${v}">${name}</option>`).join('')
  b.reason=attrs[0][0];paintTarget();if(b.candidate)b.refresh();else b.draw()
}
function paintTarget(){
  if(!$('target'))return
  const [,name,color]=cls(b.active)
  $('target').innerHTML=`写入类别<span class="spacer"></span><i class="dot" style="--color:${color}"></i><b>${name}</b>`
}
function setView(mode){
  b.mode=mode
  for(const el of $$('#view button')){
    el.classList.toggle('on',el.dataset.mode===mode)
    el.setAttribute('aria-pressed',el.dataset.mode===mode)
  }
  $('alpha').disabled=mode!=='overlay'
  b.refresh()
  if(b.candidate)predictUI()
}
function discard(){
  query++;thinking=false;b.prompts=[];b.vertices=[];b.candidate=null;pointType='pos';b.refresh();undoState();predictUI()
}
function selectTool(tool){
  b.tool=tool;b.cursor();b.showGaps=false;b.refresh()
  for(const el of $$('#tools button')){el.classList.toggle('on',el.dataset.tool===tool);el.setAttribute('aria-pressed',el.dataset.tool===tool)}
  const [name,symbol,key,help]=tools[tool]
  $('toolTitle').innerHTML=icon(symbol)+name+'<span class="spacer"></span>'+(tool==='ai'?`<span class="local">${model.ready?'本机就绪':'未加载'}</span>`:`<kbd>${key}</kbd>`)
  if(tool==='ai'){
    $('toolOptions').innerHTML=`<div class="model"><span>分割模型</span><span title="${esc(model.detail)}"><b>${esc(model.name)}</b><small>CPU</small></span></div>
      <div class="segment" id="promptBar"><button data-p="pos">${icon('circle-plus')}正点</button><button data-p="neg">${icon('circle-minus')}负点</button></div>
      <p id="predictText"></p>
      <div id="target"></div><div class="row"><button class="primary grow" id="accept" disabled>${icon('check')}确认写入</button>
      <button id="discard" class="icon" title="清除提示和候选 · Esc">${icon('rotate-ccw')}</button></div>`
    $('accept').onclick=accept;$('discard').onclick=discard
    for(const el of $$('#promptBar button'))el.onclick=()=>{pointType=el.dataset.p;predictUI()}
    predictUI()
  }else{
    const brush=['brush','eraser'].includes(tool)
    $('toolOptions').innerHTML=`${brush?'<div class="split">画笔直径<b id="size"></b></div><input id="diameter" type="range" min="1" max="101" step="2" aria-label="画笔直径">':''}
      <p>${help}</p>${['fill','polygon','brush'].includes(tool)?'<div id="target"></div>':''}
      ${tool==='polygon'?'<button id="closePath" class="wide">闭合多边形　↵</button>':''}`
    if(brush){
      $('diameter').value=b.brush
      $('diameter').oninput=()=>{b.brush=+$('diameter').value;$('size').textContent=b.brush+' px';b.draw()}
      $('diameter').oninput()
    }
    if(tool==='polygon')$('closePath').onclick=()=>b.closePath()
  }
  paintTarget();undoState()
}
function switchTool(t){
  if(t!==b.tool)leave(()=>{discard();selectTool(t)})
}
function predictUI(error){
  if(!$('promptBar'))return
  for(const el of $$('#promptBar button'))el.classList.toggle('on',pointType===el.dataset.p)
  const has=b.prompts.length>0
  const hiddenCandidate=b.mode==='raw'||b.mode==='solid'
  $('accept').disabled=!b.candidate||thinking||hiddenCandidate
  $('discard').disabled=!has
  const text=$('predictText')
  text.className=error?'bad':thinking?'busy':''
  if(error||!model.ready)text.textContent=error||model.detail
  else if(thinking)text.innerHTML=icon('loader-circle','spin')+'　正在本机计算候选边界…'
  else if(b.candidate&&hiddenCandidate)text.textContent='候选暂时隐藏，请切回叠加或边界核对。'
  else if(b.candidate){
    let count=0,free=0
    b.candidate.forEach((v,i)=>{if(v){count++;if(b.labels[i]===254)free++}})
    text.textContent=`候选 ${fmt(count)} px · ${b.prompts.length} 个提示点。${b.protect&&free<count?'保护后可写 '+fmt(free)+' px。':'检查边界，再确认写入。'}`
  }else text.textContent='左键点击目标内部，右键排除误选区域。支持追加多个提示点。'
}
function point(x,y,negative){
  if(!model.ready){tip(model.detail);return}
  const prompt=negative?'neg':pointType
  if(prompt==='neg'&&!b.prompts.some(p=>p.prompt==='pos')){tip('先在目标内部给一个正点');return}
  if(b.prompts.some(p=>p.x===x&&p.y===y))return
  if(b.prompts.length>=64){tip('单次最多 64 个提示点');return}
  b.prompts.push({x,y,prompt});predict()
}
async function predict(){
  const id=++query
  thinking=true;b.candidate=null;setView('overlay');predictUI();undoState()
  try{
    const r=await api(tileUrl('/predict'),{points:b.prompts})
    if(id!==query)return
    thinking=false;guessName=r.model;b.candidate=decode(r.mask);b.refresh();predictUI()
  }catch(e){if(id===query){thinking=false;predictUI(e.message)}}
}
function accept(){
  if(!b.candidate||thinking||busy)return
  if(b.raw||b.mode==='raw'||b.mode==='solid'){tip('请先切换至叠加或边界模式核对候选');return}
  const oid='obj_'+crypto.randomUUID().slice(0,12)
  const ok=b.apply(paint=>b.candidate.forEach((v,i)=>{if(v)paint(i)}),n=>{
    b.document.prompts.push(...b.prompts.map(p=>({...p,object_id:oid,note:guessName})))
    b.document.history.push({object_id:oid,model:guessName,class_id:b.active,reason:b.reason,changed_pixels:n,
      reviewed_at:new Date().toISOString(),protected:b.protect})
  })
  if(ok){discard();tip('已写入'+cls(b.active)[1]+'，可用 Ctrl+Z 撤销')}
}
function undo(redo=false){
  if(busy||b.drag)return
  if(!redo&&b.vertices.length){b.vertices.pop();b.draw();undoState();return}
  if(!redo&&b.prompts.length){b.prompts.pop();if(b.prompts.length)predict();else discard();return}
  if(!b.prompts.length&&!b.vertices.length)b.undo(redo)
}
function fill(cells){
  const apply=()=>{b.apply(paint=>cells.forEach(paint))}
  if(cells.length<=b.labels.length*.2){apply();return}
  message('确认大范围填充',`将把相连的 <b>${fmt(cells.length)} 个像元</b>（全图 ${fraction(cells.length,b.labels.length)}）标为<b>${cls(b.active)[1]}</b>。只在整片区域类别一致时使用。`,[['取消'],['确认填充',()=>{closeDialog();apply()},'primary']])
}
function issue(x,y){
  message('添加复核疑点',`<p>列 ${x}　行 ${y} · ${esc(b.meta.id)}</p><textarea rows="3" id="question" maxlength="500" placeholder="例：桥下暗带是否为可判读的水体？"></textarea>`,[
    ['取消'],['记录疑点',()=>{
      const question=$('question').value.trim()
      if(!question)throw Error('请输入需要复核的问题。')
      const old=b.snapshot()
      b.document.issues.push({issue_id:'Q'+String(b.document.issues.length+1).padStart(3,'0'),x,y,question,resolved:false})
      closeDialog();b.commit(old)
    },'primary']])
  $('question').focus()
}
function listIssues(){
  const items=b.document.issues
  $('issueCount').textContent=items.filter(i=>!i.resolved).length
  $('issueList').innerHTML=items.map((q,i)=>`<div class="issue"><b>${esc(q.question)}</b><div class="row">
    <button data-loc="${i}" class="flat" title="定位到疑点">${icon('map-pin')}${esc(q.issue_id)}</button><span class="spacer"></span>
    <button class="flat" data-resolve="${i}">${q.resolved?'重新打开':'标记已解决'}</button></div></div>`).join('')
    ||`<div class="empty">${icon('flag')}暂无疑点，按 Q 标记</div>`
  for(const el of $$('[data-loc]'))el.onclick=()=>{const q=items[+el.dataset.loc];b.locate(q.x,q.y);setView('overlay')}
  for(const el of $$('[data-resolve]'))el.onclick=()=>{
    const old=b.snapshot(),q=items[+el.dataset.resolve];q.resolved=!q.resolved;b.commit(old)
  }
}
function blockers(){
  const reasons=[],open=b.document.issues.filter(i=>!i.resolved).length
  if(stats[254])reasons.push(fmt(stats[254])+' 个未标像元')
  if(stats[255]===b.labels.length)reasons.push('全图为忽略，缺少有效类别')
  if(open)reasons.push(open+' 个未解决疑点')
  return reasons
}
function quality(){
  const errors=blockers()
  const lines=classes.concat([[254,'未标注',colors[254]]]).map(([id,name,color])=>
    `<div class="line"><i class="dot" style="--color:${color}"></i><b>${name}</b>${id}<span class="spacer"></span>${fmt(stats[id])} px　${fraction(stats[id],b.labels.length)}</div>`).join('')
  const actions=[['关闭']]
  if(stats[254])actions.push([b.showGaps?'关闭漏标高亮':'定位未标区域',()=>{
    closeDialog();b.showGaps=!b.showGaps;setView('overlay')
    if(b.showGaps){const idx=b.labels.indexOf(254);b.locate(idx%b.w,Math.floor(idx/b.w));tip('白色斜线为未标区域，按 Esc 关闭高亮')}
  },'primary'])
  else actions.push(['导出数据',()=>{closeDialog();exportDialog()},'primary'])
  message('标注检查 · '+b.meta.id,`<p>${esc(b.meta.crs)}　·　${b.w} × ${b.h}　·　第 1 波段有效掩膜</p>${lines}
    <div class="tip ${errors.length?'warn':''}">${errors.length?'尚不能导出完整包：'+errors.join('，'):'覆盖完整。导出时将复查网格、类别和矢量回烧。'}<br>这里只检查数据完整性，不判断地物分类是否正确。</div>`,actions)
}
function exportDialog(){
  if(busy||b.drag||!b.meta)return
  const errors=blockers()
  if(gridApi&&b.meta.grid_id&&!gridUI.reviewed())errors.push('请先点击「核对本块」确认当前版本')
  const fullLabel=b.meta.practice?'导出完整练习包':'导出完整数据包'
  message('导出数据',`<p><b>${esc(b.meta.id)}</b>　标注员 ${esc(user)}　·　${esc(b.document.version)}　·　${fraction(b.labels.length-sourceInvalid-stats[254],b.labels.length-sourceInvalid)} 有效区已覆盖</p>
    ${geoApi?`<label class="shapeOption"><input id="exportShape" type="checkbox" checked><span><b>同时导出 Shapefile（.shp）</b><small>原坐标系 · ${esc(b.meta.crs)}　面、提示点与疑点分层，兼容 GIS。长文本原文保留在 GeoPackage。</small></span></label>`:''}
    <div class="line">${icon('layers')}<b>矢量草稿</b>GeoPackage 三图层 + 可恢复 JSON + 清单</div>
    <div class="line">${icon('file-archive')}<b>完整包</b>原始影像、单波段 GeoTIFF 掩膜、类别 PNG、GeoPackage、质检 CSV 与清单</div>
    <div class="tip ${errors.length?'warn':''}">${errors.length?'完整包暂不可用：'+errors.join('，')+'。未标像元不会自动转成忽略。':'导出时会读回掩膜和矢量进行核对。0 为水体，255 为忽略。'}</div>
    ${b.meta.practice?'<p class="hint">这是教学练习片。即使完整导出，也不能作为正式训练或独立测试样本。</p>':''}
    ${b.prompts.length||b.vertices.length?'<p class="bad">未确认候选、未闭合多边形均不随包导出。</p>':''}
    ${b.document.language?'<p class="hint">本图块已填写人工图文标注，将附带 text.jsonl。</p>':''}
    <p class="hint">导出包在本机 exports 目录留档，同时提供 ZIP 下载。草稿解压后，可将 draft.json 拖回本页恢复。</p>`,
    [['取消'],['导出草稿',()=>doExport('draft')],[fullLabel,()=>doExport('training'),'primary']],540)
  $('actions').lastElementChild.disabled=errors.length>0
}
async function doExport(mode){
  const shape=$('exportShape'),shapefile=shape?.checked??false
  if(shape)shape.disabled=true
  const btns=$$('#actions button'),disabled=btns.map(e=>e.disabled)
  btns.forEach(el=>el.disabled=true)
  $('close').disabled=true;$('modal').oncancel=e=>e.preventDefault()
  $('dialogError').textContent='正在保存并检查导出结果…';$('dialogError').hidden=false
  try{
    await flush()
    const result=await api(tileUrl('/export'),{mode,revision,shapefile})
    if(shapefile&&!result.report.shapefile)throw Error('当前服务版本未生成 SHP，请重新启动与当前页面版本匹配的本机服务后重试。')
    const get=()=>download('/api/download/'+encodeURIComponent(result.filename),result.filename)
    message('导出完成',`<div class="tip">${mode==='draft'?'矢量草稿已生成，未包含训练掩膜。':'GeoTIFF、PNG 和矢量回烧结果一致。'}</div>
    <p>${esc(result.filename)}</p><p>${result.report.cover_count} 个标注面 · ${result.report.prompt_count} 个提示点 · ${result.report.issue_count} 个疑点</p>
    ${shapefile?`<p class="shapeResult">${icon('map')} 解压 ZIP 后打开 <b>shapefile/cover.shp</b>。请将同名的 .shx、.dbf、.prj、.cpg 一起保留。${result.report.shapefile.truncated_fields?'部分长文本已截短，请在 labels.gpkg 查看原文。':''}</p>`:''}
    <p>${esc(result.report.review_status)}。已在本机 exports 目录保留一份。</p>`,[['再次下载',get],['完成',null,'primary']])
    get()
  }finally{
    if(shape)shape.disabled=false
    btns.forEach((el,i)=>el.disabled=disabled[i]);$('close').disabled=false;$('modal').oncancel=e=>{e.preventDefault();closeDialog()}
  }
}
function download(href,filename){
  const link=document.createElement('a');link.href=href;link.download=filename;document.body.append(link);link.click();link.remove()
}
function backup(){
  const data=JSON.stringify({...payload(),meta:b.meta})
  const url=URL.createObjectURL(new Blob([data],{type:'application/json'}))
  download(url,b.meta.id+'_'+user+'_recovery.json');setTimeout(()=>URL.revokeObjectURL(url),10000)
}
function showActor(){
  message('标注员与版本',`<label class="field">标注员代号<input id="actorInput" maxlength="48" value="${esc(user)}"></label>
    <label class="field">当前草稿版本<input id="versionInput" maxlength="48" value="${esc(b.document.version)}"></label>
    <p>同一图块按标注员独立保存。更换代号将切换到另一份草稿，不复制当前标注。切换代号不等同于权限隔离。</p>
    <p class="hint">版本号用于当前标注员的导出命名。每次导出另存，不覆盖已有包。</p>`,[['取消'],['应用',async()=>{
      const newUser=$('actorInput').value.trim(),version=$('versionInput').value.trim()
      if(![newUser,version].every(s=>/^[\p{L}\p{N}_-]{1,48}$/u.test(s)&&!/^(CON|PRN|NUL|AUX|LPT[1-9]|COM[1-9])$/i.test(s)))throw Error('请输入有效代号和版本，使用汉字、字母、数字、短横线或下划线。')
      if(newUser!==user){await openTile(b.meta.id,newUser)}
      else if(version!==b.document.version){b.document.version=version;changed();await flush()}
      closeDialog()
    },'primary']])
  $('actorInput').oninput=()=>$('versionInput').disabled=$('actorInput').value.trim()!==user
}
function rules(){
  message('地表覆盖分类 · v0.1',`<p>按可见地表标注。快捷键 1–6 分别选择类别码 0–5。<b>0 是水体，不是背景。</b></p>`+
    classes.map(([id,name,color,,desc])=>`<div class="line"><i class="dot" style="--color:${color}"></i><b>${id} · ${name}</b>${desc}</div>`).join('')+
    `<div class="tip">254 仅表示暂未标注，不得进入训练掩膜。255 忽略须明确原因。源影像第一波段无效区会锁为 255 / nodata。</div>
    <p class="hint">采用原网格像元中心判定。请核对影像来源和波段含义。练习影像不进入训练集。</p>`,[],580)
}
function help(){
  const rows=[['A','AI 分割：左键增加目标，右键排除误选，Enter 确认'],['P','绘制多边形：双击或 Enter 闭合，退格删顶点'],['B / E','画笔 / 橡皮擦，方括号调节直径'],['G / Q','四连通填充 / 记录复核疑点'],['1–6 / I','六类地表 / 忽略，详细判读规则见左侧'],['空格 / H','拖动平移；滚轮以指针位置为中心缩放'],['F / R','适应画布 / 按住查看原图'],['M','切换纯色与叠加，深色为未标。颜色不影响导出类别码。'],['L','坐标定位 · Alt + 左击可取点，复制像元中心经纬度'],['O / N','整景总览 / 下个未完成图块'],['PgUp / PgDn','上一个 / 下一个有效图块（整景网格）'],['Esc','丢弃候选、取消绘制或关闭漏标高亮'],['Ctrl+Z / Y','撤销 / 重做（当前打开的图块）'],['Ctrl+S','立即保存；平时自动保存到本机']]
  message('使用帮助与快捷键',`<p>第一次使用？选择标注员代号，导入 GeoTIFF，再选类别。已配置本机分割模型时，左键加正点、右键排除误选，核对后确认写入。</p>
    ${rows.map(([k,s])=>`<div class="line"><kbd>${k}</kbd>${s}</div>`).join('')}
    <div class="tip">默认保护已标区域。若要改判，可先擦除，再重新绘制，或关闭保护。只有人工确认过的 AI 候选会写入类别。</div>
    <p class="hint">当前图块：${esc(b.meta?.source_name||'—')} · 显示波段 ${b.meta?.bands.join('/')} · ${b.meta?.stretch?'2–98% 拉伸':'0–255 直显'}。快捷键不区分大小写。</p>`,[],570)
}
async function startImport(file){
  if(!file)return
  if(file.name.toLowerCase().endsWith('.json'))return restoreBackup(file)
  const data=new FormData();data.append('file',file)
  message('导入 GeoTIFF',`<p>${icon('loader-circle','spin')}　正在本机读取 ${esc(file.name)}…</p><p class="hint">仅从浏览器传到本机服务，不发送到外部服务器。</p>`,[['取消']])
  let cancelled=false;modalExit=()=>{cancelled=true}
  let r
  try{r=await api('/api/import',data)}catch(e){
    if(!cancelled)message('影像导入失败',esc(e.message)+'<p class="hint">支持内嵌地理参考、北向上且无旋转的 GeoTIFF，最大 1 GiB。请先合并外置坐标或掩膜文件。</p>');return
  }
  const release=()=>api('/api/import/'+r.token,null,'DELETE').catch(()=>{})
  if(cancelled){release();return}
  modalExit=null
  configureImport({api,message,closeDialog,flush,esc,icon,openTile,refreshGrids,
    setExit:fn=>{modalExit=fn},grids:gridCatalog,tiles,gridApi},r)
  modalExit=release
}
async function refreshGrids(gid,focus){
  try{
    const info=await api('/api/studio?actor='+encodeURIComponent(user))
    gridCatalog=info.grids;tiles=info.tiles;$('filter').value='';listTiles()
    await gridUI.show(gid,focus)
  }catch(e){tip('整景已登记，可从影像队列打开。'+e.message)}
}
const geoUI=coordinates({b,api,tip,esc,icon,message,closeDialog,locked:()=>busy,stopAuto:()=>gridUI.stopAuto()})
const gridUI=gridWorkspace({b,api,geoUI,esc,fmt,fraction,icon,tip,flush,leave,openTile,blockers,revision:()=>revision,
  user:()=>user,message,closeDialog,download,dirty:()=>dirty,locked:()=>busy,listTiles})
for(const el of $$('[data-i]'))el.outerHTML=icon(el.dataset.i)
$('classes').innerHTML=classes.map(([id,name,c,sym,help],i)=>`<button class="cls" data-id="${id}" style="--color:${c}" title="类别码 ${id} · ${help}">
  ${icon(sym)}<span>${name}</span><span class="spacer"></span><span class="code">ID ${id}</span><kbd>${i===6?'I':i+1}</kbd></button>`).join('')
$('tools').innerHTML=Object.entries(tools).map(([k,[name,sym,key]])=>
  `<button class="flat" data-tool="${k}" title="${name} · ${key}" aria-label="${name}">${icon(sym)}${k==='ai'?name:''}</button>`).join('')
for(const el of $$('.cls'))el.onclick=()=>{if(!b.drag){selectClass(+el.dataset.id);compactPanels()}}
for(const el of $$('#tools button'))el.onclick=()=>{switchTool(el.dataset.tool);compactPanels()}
for(const el of $$('#view button'))el.onclick=()=>setView(el.dataset.mode)
$('reason').onchange=()=>b.reason=+$('reason').value
$('protect').onchange=()=>{b.protect=$('protect').checked;predictUI()}
$('undo').onclick=()=>undo();$('redo').onclick=()=>undo(true)
$('flag').onclick=()=>{switchTool('issue');compactPanels()}
$('rules').onclick=$('spec').onclick=rules
$('hotkeys').onclick=$('help').onclick=help
$('save').onclick=async()=>{
  try{await flush();tip('当前标注已保存在本机')}
  catch(e){message('本窗口尚未保存',esc(e.message),[['关闭'],['下载恢复备份',backup,'primary']])}
}
$('alpha').value=DEFAULT_OPACITY;$('alphaValue').textContent=DEFAULT_OPACITY+'%'
$('alpha').oninput=()=>{b.alpha=+$('alpha').value/100;$('alphaValue').textContent=$('alpha').value+'%';b.refresh()}
$('zoomOut').onclick=()=>b.zoom(.8);$('zoomIn').onclick=()=>b.zoom(1.25)
$('zoom').onclick=()=>b.zoom(1/b.z);$('fit').onclick=()=>b.fit()
$('author').onclick=()=>{
  if(b.document){leave(showActor);return}
  if(busy)return
  message('标注员代号',`<label class="field">建议使用组内唯一代号<input id="actorInput" maxlength="48" value="${esc(user)}"></label><p>草稿按图块和代号分别保存，不会同步到其他电脑。</p>`,[
    ['取消'],['应用',async()=>{
      const who=$('actorInput').value.trim()
      if(!who)throw Error('请输入标注员代号。')
      await api('/api/studio?actor='+encodeURIComponent(who))
      user=who;localStorage.setItem(actorKey,who)
      $('author').querySelector('span').textContent='标注员 '+who
      closeDialog()
    },'primary']])
}
const vision=visionStudio({b,api,tileUrl,decode,icon,esc,fmt,flush,revision:()=>revision,tip,download,setView})
$('modelCenter').onclick=()=>leave(()=>vision.open('config'))
$('prelabel').onclick=()=>leave(()=>vision.open('prepare'))
$('resumeReview').onclick=()=>leave(()=>vision.open('review'))
$('check').onclick=()=>{if(b.document)quality()}
$('export').onclick=exportDialog
$('import').onclick=$('firstImport').onclick=$('addTile').onclick=()=>leave(()=>$('file').click())
$('file').onchange=()=>{const f=$('file').files[0];$('file').value='';safe(startImport)(f)}
$('leftToggle').onclick=()=>{
  const main=$('left').parentElement;main.classList.toggle('noLeft')
  if(innerWidth<=920)main.classList.add('noRight')
}
$('rightToggle').onclick=()=>{
  const main=$('right').parentElement;main.classList.toggle('noRight')
  if(innerWidth<=920)main.classList.add('noLeft')
}
$('searchBtn').onclick=()=>{
  const input=$('filter');input.hidden=!input.hidden
  if(!input.hidden)input.focus();else {input.value='';listTiles()}
}
$('filter').oninput=listTiles
window.onkeydown=e=>{
  if(busy||!b.document||document.querySelector('dialog[open]')||e.isComposing)return
  if(e.altKey||e.target.isContentEditable||e.target.matches('input:not([type=range]),select,textarea'))return
  const k=e.key.toLowerCase()
  if(e.ctrlKey||e.metaKey){
    if(['z','y','s'].includes(k)){
      e.preventDefault()
      if(k==='s')$('save').click()
      else undo(k==='y'||e.shiftKey)
    }
    return
  }
  if(k===' '){e.preventDefault();b.space=true;b.cursor();return}
  if(k==='r'){b.raw=true;b.draw();return}
  if(b.drag)return
  if(gridUI.key(k)){e.preventDefault();return}
  const shortcut=Object.entries(tools).find(([,v])=>v[2].toLowerCase()===k)
  if(shortcut)switchTool(shortcut[0])
  else if(/^[1-6i]$/.test(k))selectClass(k==='i'?255:+k-1)
  else if(k==='l'&&!e.repeat){e.preventDefault();geoUI.open()}
  else if(k==='f')b.fit()
  else if(k==='m'&&!e.repeat)setView(b.mode==='solid'?'overlay':'solid')
  else if(k==='?'||k==='/')help()
  else if(k==='+'||k==='=')b.zoom(1.25)
  else if(k==='-')b.zoom(.8)
  else if(k==='escape'){b.showGaps=false;geoUI.clear();discard()}
  else if(k==='backspace'){e.preventDefault();if(b.prompts.length||b.vertices.length)undo()}
  else if((k==='['||k===']')&&$('diameter')){
    $('diameter').value=b.brush+(k==='['?-2:2);$('diameter').oninput()
  }else if(k==='enter'&&(b.prompts.length||b.vertices.length)){
    e.preventDefault()
    if(b.tool==='ai')accept()
    if(b.tool==='polygon')b.closePath()
  }
}
window.onkeyup=e=>{
  if(e.key===' '){b.space=false;b.cursor()}
  if(e.key.toLowerCase()==='r'){b.raw=false;b.draw()}
}
window.addEventListener('blur',()=>{b.space=false;b.raw=false;b.cursor();b.draw()})
window.onbeforeunload=e=>{if(dirty||b.drag?.edited){e.preventDefault();e.returnValue=''}}
document.onvisibilitychange=()=>{if(document.hidden&&dirty)safe(flush)()}
window.addEventListener('dragover',e=>{e.preventDefault()})
window.addEventListener('drop',e=>{
  e.preventDefault()
  if(!document.querySelector('dialog[open]'))leave(()=>startImport(e.dataTransfer.files[0]))
})
const compact=window.matchMedia('(max-width:920px)')
function compactPanels(){
  if(compact.matches)$('left').parentElement.classList.add('noLeft','noRight')
}
compact.addEventListener('change',()=>{
  const main=$('left').parentElement
  if(compact.matches)compactPanels()
  else main.classList.remove('noLeft','noRight')
})
compactPanels()
openTile(localStorage.getItem('geolabel.last.'+user)).then(safe(async()=>{
  const requested=new URL(location.href).searchParams.get('grid')
  if(requested&&gridCatalog.some(g=>g.id===requested)){
    await gridUI.show(requested)
    history.replaceState(null,'',location.pathname)
  }
}))

$('compare').onclick=()=>leave(()=>{
  message('双标对比 · '+b.meta.id,`<p>在双方独立完成后，由复核人员对同一图块做一致性检查。</p>
    <label class="field">另一位标注员的代号<input id="other" value="${user==='A'?'B':'A'}" maxlength="48"></label>
    <div class="tip">当前标注员：${esc(user)}。仅比较双方已保存且覆盖完整的版本，不写回对方的标注。</div>`,
    [['取消'],['计算一致性',async()=>{
      const other=$('other').value.trim()
      await flush()
      const r=await api(tileUrl('/compare'),{other,revision})
      showComparison(r.report,decode(r.diff))
    },'primary']])
})
function showComparison(report,diff){
  const value=n=>n===null?'—':n.toFixed(3)
  const versions=report.versions.map(v=>esc(v.actor)+' · '+esc(v.version)+' / r'+v.revision).join('　↔　')
  const rows=report.classes.map((name,i)=>`<div><span><i class="dot" style="--color:${cls(i)[2]}"></i> ${name}</span>
      <span>${value(report.iou[i])}</span><span>${value(report.boundary_f1[i])}</span></div>`).join('')
  message('双标对比 · '+b.meta.id,`<p><b>${versions}</b></p><div class="gallery"><div>
      <canvas id="differences" width="${b.w}" height="${b.h}"></canvas>
      <div class="row"><i class="dot" style="--color:#fa5852"></i>类别分歧 ${fmt(report.disagree)}
      <i class="dot" style="--color:#ffd653"></i>有效性分歧 ${fmt(report.validity_disagree)}</div>
      <p class="hint">点击分歧图，在原画布定位。对比不会更改标注。</p></div>
      <div class="scores"><div><b>类别</b><b>IoU</b><b>边界 F1</b></div>${rows}
      <div><b>宏平均</b><b>${value(report.miou)}</b><b>${value(report.bf1)}</b></div>
      <p class="hint">共同有效 ${fmt(report.common)} / ${fmt(report.total)} px<br>有效性分歧 ${fraction(report.validity_disagree,report.total)}</p></div></div>
      <div class="tip">仅在共同有效区计算。同类四邻域内侧边界，距离容差 2 px。无定义项记为 —，不参与宏平均。这是标注一致性，不是模型精度。</div>`,[
    ['下载对比 JSON',()=>{
      const url=URL.createObjectURL(new Blob([JSON.stringify(report,null,2)],{type:'application/json'}))
      download(url,b.meta.id+'_agreement.json');setTimeout(()=>URL.revokeObjectURL(url),10000)
    }],['完成',null,'primary']],780)
  const canvas=$('differences'),ctx=canvas.getContext('2d')
  ctx.drawImage(b.picture,0,0);ctx.fillStyle='#09141d80';ctx.fillRect(0,0,b.w,b.h)
  const data=ctx.getImageData(0,0,b.w,b.h)
  diff.forEach((d,i)=>{
    if(!d)return
    const rgb=d===1?[250,88,82]:[255,214,83]
    for(let j=0;j<3;j++)data.data[4*i+j]=rgb[j]*.69+data.data[4*i+j]*.50
  })
  ctx.putImageData(data,0,0)
  canvas.onclick=e=>{
    const r=canvas.getBoundingClientRect()
    const x=Math.floor(e.offsetX/r.width*b.w),y=Math.floor(e.offsetY/r.height*b.h)
    closeDialog();compactPanels();b.locate(x,y)
  }
}

$('caption').onclick=()=>{
  if(!b.document||busy)return
  const fields=[
    ['caption','场景描述','只写图上可见的地物、位置和空间关系。'],
    ['question','空间问题（选填）','围绕这张影像提出一个可核查的问题。'],
    ['answer','人工回答','与问题配对，不凭颜色推断波段或传感器。'],
    ['evidence','证据或不确定性（选填）','判读依据、参考时相或证据局限。']
  ]
  const previous=b.document.language||{}
  const form=fields.map(([key,label,hint])=>`<label class="field">${label}
    <textarea id="lang-${key}" rows="${key==='caption'?3:2}" placeholder="${hint}" maxlength="2000">${esc(previous[key]||'')}</textarea></label>`).join('')
  message('图文标注 · '+b.meta.id,form+
    '<div class="tip">记录整幅图块的一条人工描述和 / 或一组问答，随导出包写入 text.jsonl。全部留空则移除图文记录。</div>',[
      ['取消'],['保存图文',async()=>{
        const next=Object.fromEntries(fields.map(([key])=>[key,$('lang-'+key).value.trim()]))
        if(!!next.question!==!!next.answer)throw Error('问题与回答必须成对填写。')
        if(next.evidence&&!next.caption&&!next.question)throw Error('请同时填写描述或问答。')
        const old=b.snapshot()
        if(next.caption||next.question)b.document.language=next
        else delete b.document.language
        b.commit(old);await flush();closeDialog()
      },'primary']],520)
}

async function restoreBackup(file){
  if(file.size>24*1024**2)throw Error('单图块备份过大，请选择导出草稿内的 draft.json。')
  let data
  try{data=JSON.parse(await file.text())}catch{throw Error('无法解析备份 JSON。')}
  if(!data?.meta?.id||!data.state||!data.labels||!data.reasons)throw Error('请使用草稿中的 draft.json，而不是清单或统计文件。')
  const id=data.meta.id
  if(!tiles.some(m=>m.id===id)){
    const info=await api('/api/studio?actor='+encodeURIComponent(user)+'&locate='+encodeURIComponent(id))
    if(!info.located||info.located!==data.meta.grid_id)throw Error('请先导入同编号、同网格的原始图块或整景，再恢复备份。')
  }
  message('恢复草稿 · '+id,`<p>备份来自标注员 <b>${esc(data.state.annotator)}</b>，将恢复到独立代号下，不修改现有标注。</p>
    <label class="field">新标注员代号<input maxlength="48" id="newActor" value="R_${Date.now().toString().slice(-6)}"></label>
    <p class="hint">恢复的副本与原稿不相互独立，不应作为另一份盲标参与对比。</p>`,[
      ['取消'],['恢复到新草稿',async()=>{
        const who=$('newActor').value.trim();await flush()
        await api('/api/tile/'+encodeURIComponent(id)+'/restore?actor='+encodeURIComponent(who),data)
        closeDialog();await openTile(id,who)
      },'primary']])
}
