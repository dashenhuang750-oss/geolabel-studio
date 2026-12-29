// An upload can become either a single original-grid chip or a persistent scene.
export function configureImport({api,message,closeDialog,flush,esc,icon,openTile,refreshGrids,setExit,grids,tiles,gridApi},r){
  const $=id=>document.getElementById(id)
  const url='/api/import/'+r.token,m=r.meta
  const fits=m.width<=2048&&m.height<=2048
  const sizes=[256,512,1024,2048]
  const crops=sizes.filter(n=>n<=Math.min(m.width,m.height))
  if(!fits&&!crops.length)crops.push(Math.min(m.width,m.height))
  const used=new Set([...tiles,...grids].map(t=>t.id.toLowerCase()))
  let proposed=r.suggested.slice(0,28),suffix=1
  while(used.has(proposed.toLowerCase()))proposed=r.suggested.slice(0,24)+'_'+(++suffix)
  let grid=gridApi&&!fits,focus=null,waiting=false
  const options=ns=>ns.map(n=>`<option value="${n}">${n} × ${n}</option>`).join('')
  message('导入影像',`<p><b>${esc(r.name)}</b>　${m.width} × ${m.height}　·　${m.count} 波段 ${esc(m.dtype)}　·　${esc(m.crs)}</p>
    <div id="importModes" class="segment" ${gridApi?'':'hidden'}>
      <button id="importGrid">${icon('grid-2x2')}整景网格 · 连续标注</button>
      <button id="importSingle">${icon('square-dashed')}单个窗口</button></div>
    <div class="gallery"><div><canvas id="overview"></canvas>
      <p class="hint" id="importHint"></p>
      <label class="field">显示波段（R / G / B）<div class="triplet">${m.bands.map((v,i)=>`<input type="number" min="1" max="${m.count}" value="${v}" id="b${i}">`).join('')}</div></label>
      <label><input id="stretch" type="checkbox" ${m.stretch?'checked':''}> 2–98% 拉伸（仅显示与 AI 输入）</label></div>
    <div><label class="field"><span id="codeTitle"></span><input id="tileCode" maxlength="32" value="${esc(proposed)}"></label>
      <div id="oneWindow">
        <div class="twocol"><label class="field">左上列 X<input type="number" min="0" id="col" value="0"></label><label class="field">左上行 Y<input type="number" min="0" id="row" value="0"></label></div>
        <label class="field">裁取尺寸<select id="crop">${fits?'<option value="0">整幅原网格</option>':''}${options(crops)}</select></label>
      </div>
      <div id="gridWindow"><label class="field">网格边长<select id="gridSize">${options(sizes)}</select></label>
        <div id="gridEstimate"></div></div>
      <label class="field">空间关联组（选填）<input id="group" maxlength="100" placeholder="城市 / 原景 / 空间块"></label>
      <label><input type="checkbox" id="practice"> 仅用于练习，不进入训练</label>
    </div></div>
    <div class="tip" id="importInfo"></div>`,[['取消'],['确认导入',commit,'primary']],846)
  const canvas=$('overview'),g=canvas.getContext('2d'),img=new Image()
  const bands=()=>[0,1,2].map(i=>+$('b'+i).value)
  $('gridSize').value='512'
  if(!fits&&crops.includes(512))$('crop').value='512'
  function preview(){
    img.src=`${url}/preview?bands=${bands().join(',')}&stretch=${+$('stretch').checked}`
  }
  function dimensions(){
    return grid?[+$('gridSize').value,+$('gridSize').value]:
      [+$('crop').value||m.width,+$('crop').value||m.height]
  }
  function draw(){
    const [w,h]=dimensions()
    const rows=Math.ceil(m.height/h),cols=Math.ceil(m.width/w)
    if(grid){
      $('gridEstimate').innerHTML=`<b>${rows} 行 × ${cols} 列　·　${(rows*cols).toLocaleString()} 格</b>
        <span>${rows*cols>50000?'超过 50,000 格，请增大边长':'实际可标数将在排除全无效格后显示'}。${m.width%w||m.height%h?'边缘保留实际尺寸，不重叠。':''}</span>`
    }
    if(!img.naturalWidth)return
    canvas.width=img.naturalWidth;canvas.height=img.naturalHeight
    const sx=canvas.width/m.width,sy=canvas.height/m.height
    g.drawImage(img,0,0)
    if(grid){
      g.strokeStyle='#ecfffed0';g.lineWidth=Math.max(.6,canvas.width/930)
      g.beginPath()
      for(let x=0;x<cols;x+=Math.max(1,Math.ceil(cols/130))){g.moveTo(x*w*sx,0);g.lineTo(x*w*sx,canvas.height)}
      for(let y=0;y<rows;y+=Math.max(1,Math.ceil(rows/130))){g.moveTo(0,y*h*sy);g.lineTo(canvas.width,y*h*sy)}
      g.stroke()
      if(!focus)return
    }
    const x=grid?focus[1]*w:+$('col').value,y=grid?focus[0]*h:+$('row').value
    g.lineWidth=Math.max(2,canvas.width/230);g.strokeStyle='#6affcd'
    g.strokeRect(x*sx,y*sy,Math.min(w,m.width-x)*sx,Math.min(h,m.height-y)*sy)
  }
  function switchMode(on){
    grid=on
    $('oneWindow').hidden=grid;$('gridWindow').hidden=!grid
    $('importGrid').classList.toggle('on',grid);$('importSingle').classList.toggle('on',!grid)
    $('codeTitle').textContent=grid?'整景编号（自动追加行列号）':'图块编号'
    $('tileCode').maxLength=grid?32:48
    $('importHint').textContent=grid?'点击预览可指定起始格。导入后在全景图上选块或框选一片区域。':'点击预览图移动窗口，只截取原像元，不重采样。'
    $('importInfo').textContent=(grid?'本机保留一份整景副本，自动建立网格，打开图块时按原像素裁取。':'只保存当前选定的图块。')+'请核实影像授权；外置坐标和掩膜文件请先内嵌。'
    $('actions').lastElementChild.textContent=grid?'创建整景网格':'确认导入'
    $('dialogError').hidden=true
    draw()
  }
  async function commit(){
    if(waiting)return
    const [width,height]=dimensions()
    const common={id:$('tileCode').value.trim(),group:$('group').value.trim(),
      practice:$('practice').checked,bands:bands(),stretch:$('stretch').checked}
    if(!common.id||common.id.length>(grid?32:48))throw Error(grid?'整景编号需要 1–32 个字符。':'请填写图块编号。')
    if(grid&&Math.ceil(m.width/width)*Math.ceil(m.height/height)>50000)throw Error('请增大网格边长或先分幅。')
    if(!grid&&(!$('col').value||!$('row').value))throw Error('请输入左上列、行。')
    const body=grid?{...common,size:width}:{...common,width,height,x:+$('col').value,y:+$('row').value}
    const modal=$('modal'),cancel=modal.oncancel,info=$('importInfo'),oldText=info.innerHTML
    waiting=true;modal.oncancel=e=>e.preventDefault();$('close').disabled=true
    $('content').inert=true;$('actions').inert=true
    info.innerHTML=icon('loader-circle','spin')+(grid?'　正在保存整景、检查有效像元并建立网格…':'　正在裁取原网格影像…')
    try{
      await flush()
      const result=await api(url+(grid?'/grid':'/commit'),body)
      setExit(null);closeDialog()
      if(grid)await refreshGrids(result.grid.id,focus)
      else await openTile(result.meta.id)
    }finally{
      info.innerHTML=oldText;waiting=false;modal.oncancel=cancel;$('close').disabled=false
      $('content').inert=false;$('actions').inert=false
    }
  }
  img.onload=()=>{if(canvas.isConnected)draw()}
  img.onerror=()=>{if(canvas.isConnected){$('dialogError').textContent='预览不可用，请检查波段编号和影像。';$('dialogError').hidden=false}}
  for(const k of ['b0','b1','b2','stretch'])$(k).onchange=preview
  $('importGrid').onclick=()=>switchMode(true);$('importSingle').onclick=()=>switchMode(false)
  $('row').oninput=$('col').oninput=draw
  $('crop').onchange=()=>{$('col').value=$('row').value=0;draw()}
  $('gridSize').onchange=()=>{focus=null;draw()}
  canvas.onclick=e=>{
    const rect=canvas.getBoundingClientRect(),s=Math.min(rect.width/m.width,rect.height/m.height)
    const x=(e.clientX-rect.left-rect.width/2)/s+m.width/2,y=(e.clientY-rect.top-rect.height/2)/s+m.height/2
    if(x<0||x>=m.width||y<0||y>=m.height)return
    const [w,h]=dimensions()
    if(grid)focus=[Math.floor(y/h),Math.floor(x/w)]
    else{
      $('col').value=Math.max(0,Math.min(m.width-w,Math.round(x-w/2)))
      $('row').value=Math.max(0,Math.min(m.height-h,Math.round(y-h/2)))
    }
    draw()
  }
  switchMode(grid);preview()
}
