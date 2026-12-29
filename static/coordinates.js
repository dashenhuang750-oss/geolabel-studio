// Coordinates are display/navigation state, never training labels or model prompts.
const $=id=>document.getElementById(id)
const pair=p=>`${p.lon.toFixed(8)}, ${p.lat.toFixed(8)}`
const label=p=>`WGS84  ${p.lon.toFixed(7)}°  ${p.lat.toFixed(7)}°`
const exact=(n,mode)=>String(Number(n.toFixed(mode==='pixel'?0:9)))
const native=(p,meta)=>[p.x,p.y].map(v=>v.toFixed(meta.units==='degree'?8:3)).join('  /  ')
const fields={
  wgs84:['经度 (°)','纬度 (°)','lon','lat'],
  native:['原图 X','原图 Y','x','y'],
  pixel:['列（从 0 起）','行（从 0 起）','col','row']
}
const isInside=(p,b)=>p&&p.x>=0&&p.y>=0&&p.x<b.w&&p.y<b.h

export function coordinates({b,api,tip,esc,icon,message,closeDialog,stopAuto,locked}){
  let enabled=false, pin=null, last=null, cursor=null, timer, generation=0, inspection=0
  const url=(meta,whole)=>`/api/${whole?'grids':'tile'}/${encodeURIComponent(meta.id)}/locate`
  const lookup=(meta,whole,mode,x,y)=>api(url(meta,whole),{mode,x,y})
  function clear(){
    inspection++;pin=null
    $('locationPin').hidden=$('pinInfo').hidden=true
    hover(null)
  }
  function reset(available){
    enabled=available
    $('geoLocate').disabled=!enabled||!b.meta
    $('gridGeo').hidden=!enabled
    $('wgs84').hidden=!enabled
    last=null
    clear()
  }
  function draw(){
    if(!pin)return
    const mark=$('locationPin')
    mark.hidden=b.raw
    mark.style.left=(b.ox+(pin.col+.5)*b.z)+'px'
    mark.style.top=(b.oy+(pin.row+.5)*b.z)+'px'
    $('pinInfo').hidden=b.raw
  }
  function focus(point,zoom=true){
    inspection++;pin=point
    hover(null)
    $('pinWgs').textContent=label(point)
    $('pinNative').textContent=`${point.valid?'':'NoData · '}列 ${point.col}  行 ${point.row} · ${point.crs}  ${native(point,b.meta)}`
    $('pinInfo').classList.toggle('invalid',!point.valid)
    $('pinInfo').hidden=false
    if(zoom)b.locate(point.col,point.row)
    draw()
    if(!point.valid)tip('定位处是源影像无效区，只能查看坐标，不能绘制类别。')
  }
  function hover(p){
    const w=$('wgs84')
    clearTimeout(timer)
    const stamp=++generation
    cursor=null
    if(!enabled||!isInside(p,b)){w.textContent=pin?label(pin):'WGS84　—';return}
    const col=Math.floor(p.x),row=Math.floor(p.y),meta=b.meta
    cursor={col,row}
    if(last&&last.col===col&&last.row===row){w.textContent=label(last);return}
    w.textContent='WGS84　…'
    // Do not read a raster or reproject on every pointer event while painting.
    timer=setTimeout(async()=>{
      try{
        const result=await lookup(meta,false,'pixel',col,row)
        if(stamp!==generation||b.meta!==meta)return
        last=result;w.textContent=label(result)
      }catch{
        if(stamp===generation)w.textContent='WGS84 暂不可用'
      }
    },145)
  }
  async function inspect(p){
    if(!enabled||locked()||!isInside(p,b))return
    stopAuto()
    const meta=b.meta,stamp=++inspection
    try{
      const pt=await lookup(meta,false,'pixel',Math.floor(p.x),Math.floor(p.y))
      if(stamp===inspection&&b.meta===meta)focus(pt,false)
    }catch(e){if(stamp===inspection)tip(e.message)}
  }
  function dialog(meta,whole,seed,apply){
    if(!enabled||locked()||b.drag)return
    stopAuto()
    const title=whole?'整景坐标定位':'图块坐标定位'
    message(title,`<div id="geoLookup">
      <div class="geoContext">${icon('map')}<b>${esc(meta.id)}</b><span>${esc(meta.crs)} · ${meta.width} × ${meta.height}</span></div>
      <div class="segment" id="geoModes" aria-label="输入坐标类型">
        <button data-system="wgs84" class="on">WGS84 经纬度</button>
        <button data-system="native">原图坐标</button>
        <button data-system="pixel">像素列行</button>
      </div>
      <div class="twocol">
        <label class="field"><span id="geoXName"></span><input id="geoX" autocomplete="off" inputmode="decimal"></label>
        <label class="field"><span id="geoYName"></span><input id="geoY" autocomplete="off" inputmode="decimal"></label>
      </div>
      <div id="geoHint"></div>
      <div id="geoReference"><span>正在读取参考点…</span><button id="useReference" class="flat" disabled>填入参考点</button></div>
      <div class="hint">按影像内嵌地理参考换算，定位到所在像元中心。${whole?'进入所选图块后将显示定位点。':'按住 Alt 左击画布可直接取点，不改变标注。'}定位精度取决于底图配准。</div>
    </div>`,[['取消'],[whole?'定位到网格':'定位到画布',submit,'primary']],510)
    const form=$('geoLookup'),inputX=$('geoX'),inputY=$('geoY'),go=$('actions').lastElementChild
    let mode='wgs84',ref=null,modified=false
    function fill(){
      if(!ref)return
      inputX.value=exact(ref[fields[mode][2]],mode)
      inputY.value=exact(ref[fields[mode][3]],mode)
      modified=false
    }
    function switchTo(key){
      mode=key;modified=false
      for(const el of $('geoModes').children){
        el.classList.toggle('on',el.dataset.system===mode)
        el.setAttribute('aria-pressed',String(el.dataset.system===mode))
      }
      $('dialogError').hidden=true
      $('geoXName').textContent=fields[mode][0];$('geoYName').textContent=fields[mode][1]
      $('geoHint').textContent={
        wgs84:'先经度，后纬度。可直接粘贴一对十进制度数，用逗号或空格分隔。',
        native:`使用 ${meta.crs}，单位：${meta.units}。请输入原图的 X、Y，不是屏幕位置。`,
        pixel:`${whole?'整景':'当前图块'}：列 0–${meta.width-1}，行 0–${meta.height-1}，请输入整数。`
      }[mode]
      inputX.value=inputY.value='';fill()
      inputX.focus();inputX.select()
    }
    async function submit(){
      const a=inputX.value.trim(),d=inputY.value.trim(),pattern=/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i
      if(![a,d].every(v=>pattern.test(v)&&Number.isFinite(Number(v))))throw Error('请完整填写两个数值坐标。')
      const key=mode
      form.inert=true
      try{
        const point=await lookup(meta,whole,key,Number(a),Number(d))
        if(!form.isConnected||!$('modal').open)return
        closeDialog();apply(point)
      }catch(e){
        if(form.isConnected&&$('modal').open)throw e
      }finally{form.inert=false}
    }
    for(const el of $('geoModes').children)el.onclick=()=>switchTo(el.dataset.system)
    for(const input of [inputX,inputY]){
      input.oninput=()=>{modified=true;$('dialogError').hidden=true}
      input.onkeydown=e=>{if(e.key==='Enter'&&!e.isComposing){e.preventDefault();go.click()}}
      input.onpaste=e=>{
        const values=e.clipboardData.getData('text').trim().split(/[,，;\s；]+/)
        if(values.length===2){
          e.preventDefault();[inputX.value,inputY.value]=values
          modified=true;$('dialogError').hidden=true
        }
      }
    }
    $('useReference').onclick=fill
    switchTo(mode)
    lookup(meta,whole,'pixel',seed.col,seed.row).then(pt=>{
      if(!form.isConnected||!$('modal').open)return
      ref=pt
      $('geoReference').firstElementChild.textContent=`参考点 · 列 ${pt.col}  行 ${pt.row}  ${pt.valid?'':'· NoData'}`
      $('useReference').disabled=false
      if(!modified){fill();if(document.activeElement===inputX)inputX.select()}
    }).catch(e=>{if(form.isConnected)$('geoReference').firstElementChild.textContent=e.message})
  }
  function open(){
    if(!b.meta)return
    const seed=pin||cursor||last||{col:Math.floor(b.w/2),row:Math.floor(b.h/2)}
    dialog(b.meta,false,seed,point=>focus(point))
  }
  $('geoLocate').onclick=open
  $('pinClear').onclick=clear
  $('pinCenter').onclick=()=>{if(pin)b.locate(pin.col,pin.row)}
  $('pinCopy').onclick=async()=>{
    if(!pin)return
    const value=pair(pin)
    try{await navigator.clipboard.writeText(value);tip('已复制 WGS84 经纬度（经度在前）')}
    catch{message('复制 WGS84 经纬度',`<input id="geoCopyText" value="${value}" readonly>`);$('geoCopyText').select()}
  }
  return {reset,hover,inspect,open,focus,draw,clear,grid:(meta,seed,apply)=>dialog(meta,true,seed,apply)}
}
