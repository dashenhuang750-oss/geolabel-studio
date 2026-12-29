// All hit tests use original pixel windows, including partial right/bottom cells.
export const statuses={
  todo:['未标','#e4e9f4'],active:['标注中','#58adff'],flagged:['需处理','#ff7775'],
  ready:['待核对','#ffca66'],reviewed:['已核对','#4ae1ac'],empty:['无效','#788493']
}
export function inScope(c,area){
  return !area||(c.row_idx>=area.r0&&c.row_idx<=area.r1&&c.col_idx>=area.c0&&c.col_idx<=area.c1)
}
const clamp=(v,min,max)=>Math.max(min,Math.min(v,max))
const rect=(a,b)=>({r0:Math.min(a.row_idx,b.row_idx),r1:Math.max(a.row_idx,b.row_idx),
  c0:Math.min(a.col_idx,b.col_idx),c1:Math.max(a.col_idx,b.col_idx)})

export function createMap(canvas,onPick,onScope,onEnter){
  const $=id=>document.getElementById(id)
  let grid,cells,image,chosen,point,scope,drag,frame,boxed=false,scale=1,ox=0,oy=0
  function setBox(on){
    boxed=on
    $('pickRect').classList.toggle('on',boxed);$('pickCell').classList.toggle('on',!boxed)
    canvas.style.cursor=on?'crosshair':'grab'
    hint()
  }
  function hint(cell){
    $('mapHover').textContent=cell?`行 ${cell.row_idx+1} · 列 ${cell.col_idx+1}　${statuses[cell.status][0]}　${cell.width} × ${cell.height}`:
      boxed?'拖动框选连续作业区域，松开后生效':'单击选块 · 双击进入 · 滚轮缩放 · 拖动平移'
  }
  function geometry(){
    const w=canvas.clientWidth,h=canvas.clientHeight
    const unit=Math.min((w-18)/grid.width,(h-18)/grid.height)*scale
    return {w,h,unit,x:(w-grid.width*unit)/2+ox,y:(h-grid.height*unit)/2+oy}
  }
  function pick(e,bound=false){
    const {unit,x,y}=geometry()
    const col=Math.floor((e.offsetX-x)/unit),row=Math.floor((e.offsetY-y)/unit)
    if(!bound&&(row<0||row>=grid.height||col<0||col>=grid.width))return null
    const r=Math.floor(clamp(row,0,grid.height-1)/grid.size),c=Math.floor(clamp(col,0,grid.width-1)/grid.size)
    return cells[r*grid.cols+c]
  }
  function draw(){
    if(frame)return
    frame=requestAnimationFrame(()=>{
      frame=null
      if(!grid||!image||!canvas.clientWidth)return
      const {w,h,unit,x,y}=geometry(),dpr=Math.min(window.devicePixelRatio||1,2)
      const g=canvas.getContext('2d')
      canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr)
      g.setTransform(dpr,0,0,dpr,0,0)
      g.drawImage(image,x,y,grid.width*unit,grid.height*unit)
      const box=drag?.start?rect(drag.start,drag.end):scope
      const pitch=unit*grid.size
      const firstCol=clamp(Math.floor(-x/pitch),0,grid.cols-1)
      const firstRow=clamp(Math.floor(-y/pitch),0,grid.rows-1)
      const lastCol=clamp(Math.floor((w-x)/pitch),0,grid.cols-1)
      const lastRow=clamp(Math.floor((h-y)/pitch),0,grid.rows-1)
      for(let r=firstRow;r<=lastRow;r++)for(let c=firstCol;c<=lastCol;c++){
        const cell=cells[r*grid.cols+c]
        const left=x+cell.x*unit,top=y+cell.y*unit,cw=cell.width*unit,ch=cell.height*unit
        const color=statuses[cell.status][1]
        if(!inScope(cell,box)||!cell.valid_count){
          g.fillStyle=cell.valid_count?'#0c101ac2':'#171c24d9'
          g.fillRect(left,top,cw,ch)
        }else if(cell.status!=='todo'){
          g.fillStyle=color+'84';g.fillRect(left,top,cw,ch)
          if(Math.min(cw,ch)>10){
            g.fillStyle=color;g.beginPath();g.arc(left+cw/2,top+ch/2,Math.min(cw*.2,6),0,2*Math.PI);g.fill()
          }
        }
        if(pitch>=3){
          g.strokeStyle=cell.status==='empty'?'#747f902e':'#f3ffff77'
          g.lineWidth=.65;g.strokeRect(left,top,cw,ch)
        }
        if(cw>=60&&ch>=35&&cell.valid_count){
          g.font='11px Consolas, monospace';g.fillStyle='#111923bb';g.fillRect(left+3,top+3,50,16)
          g.fillStyle='white';g.fillText(`${r+1} / ${c+1}`,left+6,top+15)
        }
      }
      if(box){
        const x1=box.c0*grid.size,y1=box.r0*grid.size
        const x2=Math.min((box.c1+1)*grid.size,grid.width),y2=Math.min((box.r1+1)*grid.size,grid.height)
        g.lineWidth=2;g.strokeStyle='#6bffcf';g.setLineDash([6,3])
        g.strokeRect(x+x1*unit,y+y1*unit,(x2-x1)*unit,(y2-y1)*unit);g.setLineDash([])
      }
      if(chosen){
        const sx=x+chosen.x*unit,sy=y+chosen.y*unit,sw=chosen.width*unit,sh=chosen.height*unit
        g.lineWidth=4;g.strokeStyle='#080e18';g.strokeRect(sx,sy,sw,sh)
        g.lineWidth=2;g.strokeStyle='#fff';g.strokeRect(sx,sy,sw,sh)
        g.fillStyle='#ffffff25';g.fillRect(sx,sy,sw,sh)
        if(point){
          const px=x+(point.col+.5)*unit,py=y+(point.row+.5)*unit
          g.beginPath();g.arc(px,py,5,0,Math.PI*2)
          g.lineWidth=4;g.strokeStyle='#112630';g.stroke()
          g.fillStyle='#70ffd3';g.fill();g.lineWidth=1.5;g.strokeStyle='white';g.stroke()
        }
      }
    })
  }
  function fit(){
    scale=1;ox=0;oy=0;draw()
  }
  function pan(){
    const {w,h,unit}=geometry()
    const mx=Math.max(0,(grid.width*unit-w)/2+18),my=Math.max(0,(grid.height*unit-h)/2+18)
    ox=clamp(ox,-mx,mx);oy=clamp(oy,-my,my);draw()
  }
  function zoom(factor,ax=canvas.clientWidth/2,ay=canvas.clientHeight/2){
    if(!grid)return
    const next=clamp(scale*factor,1,Math.max(32,grid.cols/4,grid.rows/4))
    const dx=ax-canvas.clientWidth/2,dy=ay-canvas.clientHeight/2
    ox=dx-(dx-ox)*next/scale;oy=dy-(dy-oy)*next/scale;scale=next
    if(scale===1)fit();else pan()
  }
  canvas.onwheel=e=>{e.preventDefault();if(!drag)zoom(Math.exp(-e.deltaY*.0019),e.offsetX,e.offsetY)}
  canvas.onpointerdown=e=>{
    if(!grid||drag||e.button!==0)return
    const start=boxed?pick(e,true):null
    drag={id:e.pointerId,x:e.offsetX,y:e.offsetY,ox,oy,start,end:start,moved:false}
    canvas.setPointerCapture(e.pointerId)
  }
  canvas.onpointermove=e=>{
    if(!grid)return
    const c=pick(e,!!drag?.start);hint(c)
    if(!drag||drag.id!==e.pointerId)return
    const dx=e.offsetX-drag.x,dy=e.offsetY-drag.y
    if(Math.hypot(dx,dy)>3)drag.moved=true
    if(drag.start){drag.end=c;draw()}
    else if(drag.moved){ox=drag.ox+dx;oy=drag.oy+dy;pan()}
  }
  canvas.onpointerup=e=>{
    if(!drag||drag.id!==e.pointerId)return
    const d=drag;drag=null
    if(d.start){setBox(false);onScope(rect(d.start,pick(e,true)));draw()}
    else if(!d.moved){const c=pick(e);if(c)onPick(c)}
  }
  canvas.onpointercancel=canvas.onlostpointercapture=()=>{drag=null;draw()}
  canvas.onpointerleave=()=>hint()
  canvas.ondblclick=e=>{const cell=grid&&pick(e);if(!boxed&&cell?.valid_count&&inScope(cell,scope))onEnter(cell)}
  $('mapFit').onclick=fit;$('mapPlus').onclick=()=>zoom(1.45);$('mapMinus').onclick=()=>zoom(1/1.45)
  $('pickCell').onclick=()=>setBox(false);$('pickRect').onclick=()=>setBox(true)
  $('entireGrid').onclick=()=>{setBox(false);onScope(null);fit()}
  new ResizeObserver(draw).observe(canvas)
  return {
    load(data,img){grid=data.grid;cells=data.cells;image=img;chosen=null;scope=null;drag=null;setBox(false);fit()},
    update(cell,area,locate=false,target=null){
      chosen=cell;scope=area;point=target
      if(locate&&chosen){
        const {unit,x,y,w,h}=geometry()
        const cx=(point?point.col+.5:chosen.x+chosen.width/2)*unit
        const cy=(point?point.row+.5:chosen.y+chosen.height/2)*unit
        if(x+cx<0||y+cy<0||x+cx>w||y+cy>h){ox+=w/2-x-cx;oy+=h/2-y-cy;pan()}
      }
      draw()
    }
  }
}
