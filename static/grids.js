import {createMap,inScope,statuses} from './grid-map.js'

const $=id=>document.getElementById(id)
const gridUrl=id=>'/api/grids/'+encodeURIComponent(id)
const actorQuery=actor=>'?actor='+encodeURIComponent(actor)
const isOpen=c=>c.valid_count>0&&c.pending>0
const workKey=(gid,actor)=>'geolabel.grid.'+gid+'.'+actor
function preferences(gid,actor){
  try{return JSON.parse(localStorage.getItem(workKey(gid,actor)))||{}}catch{return {}}
}
function remember(gid,actor,values){
  try{localStorage.setItem(workKey(gid,actor),JSON.stringify({...preferences(gid,actor),...values}))}catch{}
}
function nextOpen(list,cell,filter=isOpen){
  const pos=list.findIndex(c=>c.id===cell?.id)
  for(let offset=1;offset<=list.length;offset++){
    const c=list[(pos+offset)%list.length]
    if(c.id!==cell?.id&&filter(c))return c
  }
}
function makeState(data,actor,anchor){
  const {grid,cells}=data
  const p=preferences(grid.id,actor)
  const byID=new Map(cells.map(c=>[c.id,c]))
  const r={grid,cells,actor,byID,area:p.area||null}
  r.queue=cells.filter(c=>c.valid_count&&inScope(c,r.area))
  if(!r.queue.length||(anchor&&!inScope(anchor,r.area))){r.area=null;r.queue=cells.filter(c=>c.valid_count)}
  return r
}

export function gridWorkspace({b,api,geoUI,esc,fmt,fraction,icon,tip,flush,leave,openTile,blockers,revision,user,
  message,closeDialog,download,dirty,locked,listTiles}){
  let active=null,view=null,chosen=null,target=null,autoTimer=null,loading=false,running=false
  const dialog=$('atlas')
  const map=createMap($('gridMap'),pick,changeArea,c=>{pick(c);enter()})
  function notice(msg=''){$('atlasError').textContent=msg;$('atlasError').hidden=!msg}
  function renderEntries(items,term){
    return items.filter(g=>(g.id+' '+g.source_name).toLowerCase().includes(term)).map(g=>{
      const selected=b.meta?.grid_id===g.id
      const checked=selected&&active?active.cells.filter(c=>c.status==='reviewed').length:g.reviewed_count
      return `<button class="tile gridTile ${selected?'on':''}" data-grid="${esc(g.id)}" title="打开整景总览：${esc(g.source_name)}">
      <span class="gridThumb">${icon('grid-2x2')}</span><div><b>${esc(g.id)}</b>
      <small>${g.practice?'练习 · ':''}${checked} / ${g.valid_cells} 已核对</small></div>${icon('chevron-right')}</button>`
    }).join('')
  }
  function stopAuto(){
    clearTimeout(autoTimer);autoTimer=null
    $('gridAutoWrap').classList.remove('advancing')
  }
  function attach(data){
    stopAuto()
    $('gridNav').hidden=!data
    if(!data){active=null;return}
    const cell=data.cells.find(c=>c.id===b.meta.id)
    active=makeState(data,user(),cell)
    remember(active.grid.id,user(),{last:cell.id,area:active.area})
    $('gridAuto').checked=preferences(active.grid.id,user()).auto===true
    nav()
  }
  function nav(){
    if(!active)return
    const here=active.byID.get(b.meta.id),i=active.queue.indexOf(here)
    if(!here)return
    $('gridPlace').textContent=`${here.row_idx+1} 行 ${here.col_idx+1} 列 · ${i+1}/${active.queue.length}`
    $('gridPlace').title=`${active.area?'框选范围':'全部有效格'} · ${here.id} · ${statuses[here.status][0]}`
    $('gridPrev').disabled=i<=0;$('gridNext').disabled=i>=active.queue.length-1
    $('gridTodo').disabled=!nextOpen(active.queue,here)
    const verified=here.status==='reviewed'&&!dirty()&&here.revision===revision()
    $('gridConfirm').lastElementChild.textContent=verified?'已核对':'核对本块'
    $('gridConfirm').disabled=verified
    $('gridConfirm').title=verified?'当前版本已核对，修改后须重新核对':'检查无漏标和疑点后，由人工确认'
    $('gridConfirm').classList.toggle('verified',verified)
  }
  function savedState(rev,pending,unresolved,labeled){
    if(!active||!active.byID.has(b.meta.id))return
    const c=active.byID.get(b.meta.id)
    const wasOpen=c.pending>0,wasReviewed=c.status==='reviewed'
    const status=unresolved||(!pending&&!labeled)?'flagged':!pending?'ready':pending<c.valid_count?'active':'todo'
    Object.assign(c,{revision:rev,pending,unresolved,status,review:null})
    nav()
    if(wasReviewed)listTiles()
    if(!dirty()&&wasOpen&&status==='ready'&&$('gridAuto').checked&&nextOpen(active.queue,c)){
      const id=c.id
      $('gridAutoWrap').classList.add('advancing')
      tip('本块已保存，2 秒后进入下一未完成块。按 Esc 取消，本块仍待核对。')
      autoTimer=setTimeout(()=>{
        stopAuto()
        if(document.hidden||document.querySelector('dialog[open]')||dirty()||locked()||b.drag||
           b.meta.id!==id||revision()!==rev||b.prompts.length||b.vertices.length)return
        move('todo')
      },2000)
    }
  }
  function move(direction){
    if(!active||locked())return
    stopAuto()
    const c=active.byID.get(b.meta.id)
    const next=direction==='todo'?nextOpen(active.queue,c):active.queue[active.queue.indexOf(c)+direction]
    if(!next){tip(direction==='todo'?'本范围没有其他未完成图块。':'已到当前作业范围的边界。');return}
    leave(()=>openTile(next.id))
  }
  function sign(){
    if(!active)return
    stopAuto()
    const errors=blockers()
    if(errors.length){message('尚不能核对本块',`<p>${esc(errors.join('，'))}。请补齐未标范围、处理疑点，并保留可判地物。</p>`);return}
    const id=b.meta.id,who=user(),c=active.byID.get(id)
    message('核对当前图块',`<p><b>${esc(id)}</b> · 标注员 ${esc(who)}</p>
      <label class="field">核对人代号<input id="gridReviewer" value="${esc(who)}" maxlength="48"></label>
      <div class="tip">请确认已逐区检查类别、边界及忽略原因。此操作仅记录本版本的人工核对，不代替独立双标；标注发生变化后需重新核对。</div>`,
      [['取消'],['确认已核对',async()=>{
        await flush()
        const r=await api('/api/tile/'+encodeURIComponent(id)+'/review'+actorQuery(who),{
          reviewer:$('gridReviewer').value.trim(),revision:revision(),confirmed:true})
        Object.assign(c,{status:'reviewed',review:r.review,revision:r.review.revision})
        closeDialog();nav();listTiles();tip('本版本已核对，可在整景总览批量导出。')
      },'primary']])
  }
  function statusTag(c){
    const [name,color]=statuses[c.status]
    return `<span class="gridStatus" style="--state:${color}">${name}</span>`
  }
  function pick(cell,locate=false,point=null){
    if(!cell||running)return
    chosen=cell;target=point
    const allowed=inScope(cell,view.area)
    $('gridRow').value=cell.row_idx+1;$('gridCol').value=cell.col_idx+1
    const usable=cell.valid_count
    const progress=usable?fraction(usable-cell.pending,usable):'—'
    $('chosenCell').innerHTML=`<div class="gridLine"><strong>行 ${cell.row_idx+1} · 列 ${cell.col_idx+1}</strong>${statusTag(cell)}</div>
      <div class="gridCode">${esc(cell.id)}</div>
      ${point?`<div class="gridPoint"><b>${point.valid?'定位点':'定位点 · NoData'}</b><br>${point.lon.toFixed(7)}°, ${point.lat.toFixed(7)}°<br>块内列 ${point.tile_col} · 行 ${point.tile_row}</div>`:''}
      <div class="gridFact"><span>原图左上列 / 行</span>${cell.x} / ${cell.y}</div>
      <div class="gridFact"><span>实际尺寸</span>${cell.width} × ${cell.height} px</div>
      <div class="gridFact"><span>有效区覆盖</span>${progress}</div>
      <div class="gridFact"><span>剩余待标</span>${fmt(cell.pending)} px</div>
      ${cell.review?`<small>${esc(cell.review.reviewer)} · 已核对 r${cell.revision}</small>`:''}`
    $('gridEnter').disabled=!usable||!allowed||loading
    $('gridEnter').innerHTML=(!usable?'无效范围':!allowed?'不在框选范围':point?'进入定位点':cell.revision?'继续标注':'开始标注')+icon('arrow-right')
    $('gridFind').disabled=!nextOpen(view.queue,cell)
    notice(!usable?'此格第一波段全无效，连续标注会自动跳过。':!allowed?'此格不在当前框选范围。点「全景」可清除限制。':'')
    map.update(chosen,view.area,locate,point)
  }
  function summary(){
    const {grid,area,cells,queue}=view
    const scope=area?cells.filter(c=>inScope(c,area)):cells
    const counts=Object.fromEntries(Object.keys(statuses).map(s=>[s,0]))
    for(const c of scope)counts[c.status]++
    const done=counts.reviewed
    $('gridLegend').innerHTML=Object.entries(statuses).map(([k,[name,color]])=>
      `<button data-status="${k}" title="定位下一个${name}格" ${!counts[k]||k==='empty'?'disabled':''}><i style="background:${color}"></i>${name} <b>${counts[k]}</b></button>`).join('')
    for(const button of $('gridLegend').children)button.onclick=()=>{
      if(!$('batchBox').hidden)$('batchBack').click()
      const next=nextOpen(queue,chosen,c=>c.status===button.dataset.status)
      if(next)pick(next,true)
      else if(chosen)pick(chosen,true)
    }
    $('gridSummary').innerHTML=`<div class="gridLine"><b>${area?'框选进度':'整景进度'}</b><span>${fmt(done)} / ${fmt(queue.length)} 已核对</span></div>
      <div class="bar">${['reviewed','ready','flagged','active'].map(k=>`<i style="--color:${statuses[k][1]};width:${100*counts[k]/queue.length}%"></i>`).join('')}</div>
      <div class="gridFact"><span>可标 ${fmt(queue.length)} 格</span><span>跳过 ${fmt(counts.empty)} 个无效格</span></div>`
    $('scopeText').textContent=(area?`框选 · 行 ${area.r0+1}–${area.r1+1} / 列 ${area.c0+1}–${area.c1+1}`:
      `全景 · ${fmt(grid.total_cells)} 格`)+'　·　'+(grid.practice?'教学练习，不进入训练':'保留原始网格')
    $('entireGrid').textContent=area?'清除框选':'全景'
    $('batchOpen').disabled=!queue.length
  }
  function changeArea(area){
    if(running)return
    const q=view.cells.filter(c=>c.valid_count&&inScope(c,area))
    if(!q.length){notice('所选范围全部无效，请换一个区域。');return}
    view.area=area;view.queue=q;summary()
    const keep=chosen?.valid_count&&inScope(chosen,area)
    pick(keep?chosen:(q.find(isOpen)||q[0]),false,keep?target:null)
    if(!$('batchBox').hidden)batchPanel()
  }
  function chooseStatus(){
    const next=nextOpen(view.queue,chosen)
    if(next)pick(next,true)
  }
  function locate(){
    const r=Number($('gridRow').value)-1,c=Number($('gridCol').value)-1,g=view.grid
    if(!Number.isInteger(r)||!Number.isInteger(c)||r<0||c<0||r>=g.rows||c>=g.cols){
      notice(`请输入 1–${g.rows} 行，1–${g.cols} 列的整数。`);return
    }
    pick(view.cells[r*g.cols+c],true)
  }
  $('gridGeo').onclick=()=>{
    if(loading||running||!chosen)return
    const seed=target||{col:chosen.x+Math.floor(chosen.width/2),row:chosen.y+Math.floor(chosen.height/2)}
    geoUI.grid(view.grid,seed,point=>{
      const cell=view.cells[point.row_idx*view.grid.cols+point.col_idx]
      pick(cell,true,point)
    })
  }
  function close(){
    if(loading||running)return
    dialog.close()
  }
  async function enter(){
    if(!chosen?.valid_count||!inScope(chosen,view.area)||loading||running)return
    const actor=view.actor,gid=view.grid.id
    remember(gid,actor,{area:view.area})
    const dest=chosen.id,point=target
    loading=true;$('gridEnter').disabled=true
    try{
      if(dest!==b.meta?.id)await openTile(dest,actor)
      else {active=view;nav();listTiles()}
      dialog.close()
      if(point&&b.meta?.id===dest){
        geoUI.focus({...point,col:point.tile_col,row:point.tile_row})
      }
    }catch(e){notice(e.message)}
    finally{loading=false;$('gridEnter').disabled=false}
  }
  async function show(gid,start=null){
    if(loading||running)return
    stopAuto();loading=true
    try{
      await flush()
      const who=user(),img=new Image()
      img.src=gridUrl(gid)+'/overview'
      const [data]=await Promise.all([api(gridUrl(gid)+actorQuery(who)),img.decode()])
      const {grid,cells}=data
      const here=b.meta?.grid_id===gid?b.meta.id:preferences(gid,who).last
      view=makeState(data,who)
      let initial=start?cells[start[0]*grid.cols+start[1]]:view.byID.get(here)
      if(!initial||!inScope(initial,view.area))initial=view.queue.find(isOpen)||view.queue[0]
      $('atlasTitle').textContent=grid.id+' · 整景总览'
      $('atlasDesc').textContent=`${grid.width} × ${grid.height}　·　${grid.rows} 行 × ${grid.cols} 列　·　${grid.size} px　·　标注员 ${who}`
      $('gridRow').max=grid.rows;$('gridCol').max=grid.cols
      $('batchBox').hidden=true;$('cellControls').hidden=false
      $('batchOpen').hidden=false
      if(!dialog.open)dialog.showModal()
      map.load(data,img)
      loading=false;summary();pick(initial)
    }finally{loading=false}
  }
  function batchPanel(){
    const box=$('batchBox'),cells=view.queue
    $('cellControls').hidden=true;box.hidden=false;$('batchOpen').hidden=true
    const saved=cells.filter(c=>c.revision),reviewed=saved.filter(c=>c.status==='reviewed')
    box.innerHTML=`<h3>批量导出</h3>
      <select id="batchMode" aria-label="批量导出内容">
      <option value="training" ${reviewed.length?'':'disabled'}>${view.grid.practice?'完整练习包':'已核对数据包'} · ${reviewed.length} 块</option>
      <option value="draft" ${!saved.length?'disabled':!reviewed.length?'selected':''}>已保存草稿 · ${saved.length} 块</option>
      <option value="images" ${!saved.length?'selected':''}>仅导出原图切片 · ${cells.length} 块</option></select>
      <label><input id="batchWhole" type="checkbox"> 只打包足尺寸图块</label>
      <label id="batchShapeOption"><input id="batchShape" type="checkbox" checked> 同时导出 Shapefile（.shp）</label>
      <p class="hint" id="batchInfo"></p>
      <div id="batchResult"></div>
      <button id="batchStart" class="primary wide">${icon('file-archive')}生成批次 ZIP</button>
      <button id="batchBack" class="wide">返回选块</button>`
    function selection(){
      const mode=$('batchMode').value,size=view.grid.size
      return ({images:cells,training:reviewed,draft:saved})[mode].filter(c=>!$('batchWhole').checked||c.width===size&&c.height===size)
    }
    function update(){
      const mode=$('batchMode').value,list=selection()
      const info={images:'保留全部原始波段、坐标和网格，只裁图不带标注。全景打包可能耗时，请保持服务运行。',
        training:'只导出当前已核对版本，含原值影像、标签、矢量及总索引。',draft:'包含已保存的标注和可恢复草稿，不含训练影像与标签。'}
      const withShapes=mode!=='images'&&!$('gridGeo').hidden
      $('batchShapeOption').hidden=!withShapes
      $('batchShape').disabled=!withShapes
      if(withShapes&&$('batchShape').checked)info[mode]+=' 含整批汇总及各块 SHP，保留原坐标系与图块边界。'
      $('batchInfo').textContent=`本范围共 ${cells.length} 个可标格，本批 ${list.length} 块。`+info[mode]
      $('batchStart').disabled=!list.length;$('batchResult').replaceChildren()
    }
    $('batchBack').onclick=()=>{box.hidden=true;$('cellControls').hidden=false;$('batchOpen').hidden=false;notice()}
    $('batchMode').onchange=$('batchWhole').onchange=$('batchShape').onchange=update
    $('batchStart').onclick=async()=>{
      if(running)return
      const choice=selection().map(({id,revision})=>({id,revision}))
      const mode=$('batchMode').value
      const result=$('batchResult'),who=actorQuery(view.actor)
      running=true;notice()
      $('atlasContent').inert=true;$('atlasClose').disabled=$('atlasReload').disabled=true
      result.innerHTML='<progress value="0" max="1"></progress><p>正在检查版本…</p>'
      try{
        const shapefile=!$('batchShape').disabled&&$('batchShape').checked
        const job=await api(gridUrl(view.grid.id)+'/export'+who,{tiles:choice,mode,shapefile})
        for(;;){
          const status=await api('/api/grid-jobs/'+job.job_id+who)
          if(status.status==='failed')throw Error(status.error)
          if(status.status==='complete'){
            const pack=status.result
            if(shapefile&&!pack.shapefile)throw Error('服务没有生成 SHP，请重新启动与当前页面版本匹配的本机服务。')
            result.innerHTML=`<p>已在 exports 留档 · ${pack.count} 块</p><button class="wide primary" id="batchDownload">${icon('download')}下载批次 ZIP</button>`
            if(pack.shapefile){
              const hint=document.createElement('p')
              hint.textContent='整批汇总：shapefile/cover.shp，保留同名配套文件。'+(pack.shapefile.truncated_fields?'长文本原文见各块 labels.gpkg。':'')
              result.append(hint)
            }
            $('batchDownload').onclick=()=>download('/api/download/'+encodeURIComponent(pack.filename),pack.filename)
            $('batchStart').hidden=true;$('batchMode').disabled=$('batchWhole').disabled=$('batchShape').disabled=true
            break
          }
          result.querySelector('progress').value=status.done/status.total
          result.querySelector('p').textContent=`已打包 ${status.done} / ${status.total} 块，请保持服务运行。`
          await new Promise(resolve=>setTimeout(resolve,700))
        }
      }catch(e){result.replaceChildren();notice(e.message)}
      finally{running=false;$('atlasContent').inert=false;$('atlasClose').disabled=$('atlasReload').disabled=false}
    }
    update()
  }
  $('gridPrev').onclick=()=>move(-1);$('gridNext').onclick=()=>move(1);$('gridTodo').onclick=()=>move('todo')
  $('gridHome').onclick=()=>leave(()=>show(active.grid.id))
  $('gridAuto').onchange=()=>{stopAuto();remember(active.grid.id,user(),{auto:$('gridAuto').checked})}
  $('gridConfirm').onclick=()=>leave(sign)
  $('gridLocate').onclick=locate;$('gridFind').onclick=chooseStatus;$('gridEnter').onclick=enter
  $('batchOpen').onclick=batchPanel
  $('atlasClose').onclick=close;dialog.oncancel=e=>{e.preventDefault();close()}
  $('atlasReload').onclick=()=>show(view.grid.id,[chosen.row_idx,chosen.col_idx]).catch(e=>notice(e.message))
  function key(k){
    if(!active)return false
    if(k==='escape')stopAuto()
    if(k==='pageup')move(-1)
    else if(k==='pagedown')move(1)
    else if(k==='n')move('todo')
    else if(k==='o')$('gridHome').click()
    else return false
    return true
  }
  return {attach,renderEntries,show,move,key,stopAuto,nav,savedState,
    reviewed:()=>active?.byID.get(b.meta?.id)?.status==='reviewed'&&!dirty()}
}
