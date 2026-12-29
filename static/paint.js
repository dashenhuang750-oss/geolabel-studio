// Only integer pixels are stored. The viewport and CSS device-pixel ratio never affect label grids.
export const classes = [
  [0,'水体','#1970ff','waves','沿实际水线，扣除桥面与岛屿；暗色不一定是水。'],
  [1,'林木','#00ca50','trees','沿可见树冠外缘。树冠下的道路、草地或水面不推测。'],
  [2,'草地','#fff000','sprout','非农草坪、草坡及低矮草本。田埂或规则行列需查时相。'],
  [3,'人工地表','#f322ef','building-2','屋顶、铺装、桥面、道路等硬化面。施工裸土另判。'],
  [4,'耕地','#12f5ff','wheat','以田块结构和耕作证据为准，收割田需参考近时相。'],
  [5,'裸地','#ff6700','mountain','非耕作裸土、裸岩与开挖面，先排除休耕田、硬化地。'],
  [255,'忽略','#9ba8b8','ban','云、缺测、不可判阴影或证据不足。明确勾画并记录原因。']
]
export const tools = {
  hand:['平移','hand','H','拖动画布；滚轮缩放。任何工具下按住空格也能平移。'],
  polygon:['多边形','pentagon','P','单击放置顶点，双击或按 Enter 闭合。退格撤销顶点，Esc 取消。'],
  brush:['画笔','brush','B','按住左键涂绘。[ 和 ] 调整笔径，放大后可逐像元修边。'],
  eraser:['橡皮擦','eraser','E','擦除后回到未标状态，不会变成忽略。源数据无效区不可修改。'],
  fill:['连通填充','paint-bucket','G','点击填充同类别、同属性的四连通区域。面积较大时需确认，不支持整区填成忽略。'],
  issue:['标记疑点','flag','Q','单击疑点位置，记录待复核问题。疑点本身不改变地表标签。'],
  ai:['AI 分割','sparkles','A','']
}
// Display only. Neither these RGB triples nor overlay opacity belong to the label arrays.
export const DEFAULT_OPACITY = 74
export const MASK_BACKGROUND = '#222831'
export const colors = Object.fromEntries(classes.map(([id,,hex])=>[id,hex]))
colors[254]='#ffffff' // Neutral hatch for gaps/undecided regions; not a seventh class.
export const palette = Object.fromEntries(Object.entries(colors).map(([id,c])=>[id,c.slice(1).match(/../g).map(h=>parseInt(h,16))]))
const clamp=(v,lo,hi)=>Math.max(lo,Math.min(v,hi))

export function polygonPixels(vertices,w,h,paint) {
  // Scan through pixel centres; intersections are paired with a half-open edge convention.
  if(vertices.length < 3) return
  const ys=vertices.map(p=>p.y)
  const low=Math.max(0,Math.ceil(Math.min(...ys)-.5)),high=Math.min(h,Math.ceil(Math.max(...ys)-.5))
  for(let y=low; y<high; y++) {
    const cy=y+.5, xs=[]
    let b=vertices.at(-1)
    for(const a of vertices) {
      if((a.y>cy)!==(b.y>cy)) xs.push(a.x+(cy-a.y)*(b.x-a.x)/(b.y-a.y))
      b=a
    }
    xs.sort((a,b)=>a-b)
    for(let i=0;i<xs.length;i+=2) {
      const right=Math.min(w,Math.ceil(xs[i+1]-.5))
      for(let x=Math.max(0,Math.ceil(xs[i]-.5));x<right;x++) paint(y*w+x)
    }
  }
}
export function region(start,w,labels,reasons,valid) {
  const c=labels[start],r=reasons[start],seen=new Uint8Array(labels.length),q=new Int32Array(labels.length)
  let end=0
  function add(i) {
    if(valid[i] && !seen[i] && labels[i]===c && reasons[i]===r) {q[end++]=i;seen[i]=1}
  }
  add(start)
  for(let k=0;k<end;k++) {
    const i=q[k]
    if(i%w) add(i-1)
    if(i%w!==w-1) add(i+1)
    add(i-w);add(i+w)
  }
  return q.subarray(0,end)
}
export class Board {
  constructor(canvas,events) {
    this.canvas=canvas;this.ctx=canvas.getContext('2d')
    this.layer=document.createElement('canvas');this.lctx=this.layer.getContext('2d')
    this.events=events;this.mode='overlay';this.alpha=DEFAULT_OPACITY/100;this.brush=13
    this.active=0;this.reason=0;this.protect=true;this.tool='ai';this.raw=false
    this.frames=[];this.future=[];this.vertices=[];this.prompts=[];this.candidate=null
    new ResizeObserver(()=>this.resize()).observe(canvas.parentNode)
    canvas.onwheel=e=>{
      e.preventDefault()
      if(!this.document||this.drag)return
      this.zoom(Math.exp(-e.deltaY*.0018),e.offsetX,e.offsetY)
    }
    canvas.oncontextmenu=e=>e.preventDefault()
    canvas.onpointerdown=e=>this.down(e)
    canvas.onpointermove=e=>this.move(e)
    canvas.onpointerup=e=>this.up(e)
    canvas.onlostpointercapture=e=>this.up(e)
    canvas.onpointerleave=()=>{this.hover=null;events.hover(null);this.draw()}
    canvas.ondblclick=e=>{if(!e.altKey&&this.tool==='polygon')this.closePath()}
  }
  load(meta,picture,labels,reasons,valid,doc) {
    Object.assign(this,{meta,picture,labels,reasons,valid,document:doc,w:meta.width,h:meta.height,
      frames:[],future:[],vertices:[],prompts:[],candidate:null,drag:null,hover:null,showGaps:false,space:false})
    this.layer.width=this.w;this.layer.height=this.h
    this.overlay=this.lctx.createImageData(this.w,this.h)
    this.refresh();this.fit()
  }
  resize(){
    const box=this.canvas.getBoundingClientRect(),dpr=devicePixelRatio||1
    const prev=[this.W,this.H]
    this.W=box.width;this.H=box.height
    this.canvas.width=Math.round(this.W*dpr);this.canvas.height=Math.round(this.H*dpr)
    this.ctx.setTransform(dpr,0,0,dpr,0,0)
    if(!this.document)return
    if(this.fitted || !prev[0]) this.fit()
    else {this.ox+=(this.W-prev[0])/2;this.oy+=(this.H-prev[1])/2;this.draw()}
  }
  fit(){
    if(!this.document)return
    this.z=Math.max(.005,Math.min((this.W-36)/this.w,(this.H-40)/this.h))
    this.ox=(this.W-this.w*this.z)/2;this.oy=(this.H-this.h*this.z)/2
    this.fitted=true;this.draw()
  }
  zoom(r,x=this.W/2,y=this.H/2) {
    if(!this.document)return
    const z=clamp(this.z*r,Math.min(.1,this.W/this.w/2,this.H/this.h/2),70)
    this.ox=x-(x-this.ox)*z/this.z;this.oy=y-(y-this.oy)*z/this.z;this.z=z
    this.fitted=false;this.draw()
  }
  locate(x,y){
    this.z=Math.max(this.z,3.5);this.fitted=false
    this.ox=this.W/2-(x+.5)*this.z;this.oy=this.H/2-(y+.5)*this.z;this.draw()
  }
  refresh(){
    if(!this.document)return
    const out=this.overlay.data, w=this.w, a=this.labels, solid=this.mode==='solid'
    const c=solid?null:this.candidate, fill=Math.round(this.alpha*255)
    for(let i=0;i<a.length;i++){
      const k=4*i,id=a[i],proposal=c&&c[i],gap=!solid&&this.showGaps&&id===254
      if(id===254&&!proposal&&!gap){out[k+3]=0;continue}
      const p=proposal?c:a, edge=i%w===0||i%w===w-1||p[i]!==p[i-1]||p[i]!==p[i+1]||p[i]!==p[i-w]||p[i]!==p[i+w]
      const stripe=(proposal||gap)&&(i%w+Math.floor(i/w))%10<3
      const color=proposal?palette[edge||stripe?254:this.active]:palette[id]
      out[k]=color[0];out[k+1]=color[1];out[k+2]=color[2]
      out[k+3]=solid?255:proposal?(edge?255:stripe?188:145):gap?(stripe?230:22)
        :this.mode==='outline'?(edge?255:0):edge?Math.min(255,fill*1.25):fill
    }
    this.lctx.putImageData(this.overlay,0,0);this.draw()
  }
  draw(){
    if(this.frame)return
    this.frame=requestAnimationFrame(()=>{this.frame=0;this.render()})
  }
  render(){
    if(!this.document)return
    const {ctx:g,z,ox,oy,w,h,W,H}=this
    g.clearRect(0,0,W,H)
    g.save();g.translate(ox,oy);g.scale(z,z)
    const solid=this.mode==='solid'&&!this.raw
    if(solid){g.fillStyle=MASK_BACKGROUND;g.fillRect(0,0,w,h)}
    else {g.imageSmoothingEnabled=z<2.2;g.drawImage(this.picture,0,0,w,h)}
    g.imageSmoothingEnabled=false
    const overlay=!this.raw&&this.mode!=='raw'
    if(overlay)g.drawImage(this.layer,0,0)
    g.strokeStyle='#ffffff38';g.lineWidth=1/z;g.strokeRect(0,0,w,h)
    if(z>=14 && !this.raw) {
      g.beginPath()
      for(let x=0;x<=w;x++){g.moveTo(x,0);g.lineTo(x,h)}
      for(let y=0;y<=h;y++){g.moveTo(0,y);g.lineTo(w,y)}
      g.strokeStyle='#ffffff20';g.stroke()
    }
    g.restore()
    const u=x=>ox+x*z,v=y=>oy+y*z
    if(overlay) for(const {x,y,resolved} of this.document.issues){
      if(resolved)continue
      g.save();g.translate(u(x+.5),v(y+.5));g.beginPath();g.moveTo(0,0);g.lineTo(0,-20);g.lineTo(15,-16);g.lineTo(0,-10)
      g.fillStyle='#ffbd56';g.fill();g.strokeStyle='#392411';g.lineWidth=1.7;g.stroke();g.restore()
    }
    if(!this.raw&&!solid)for(const {x,y,prompt} of this.prompts) {
      const ax=u(x+.5),ay=v(y+.5)
      g.beginPath();g.arc(ax,ay,7.5,0,2*Math.PI);g.fillStyle=prompt==='pos'?'#0eaf84':'#f45d52';g.fill()
      g.strokeStyle='white';g.lineWidth=1.8;g.stroke()
      g.beginPath();g.moveTo(ax-3.5,ay);g.lineTo(ax+3.5,ay)
      if(prompt==='pos'){g.moveTo(ax,ay-3.5);g.lineTo(ax,ay+3.5)}g.stroke()
    }
    if(this.vertices.length) {
      const list=[...this.vertices]
      if(this.hover)list.push(this.hover)
      g.beginPath();for(const p of list)g.lineTo(u(p.x),v(p.y))
      g.fillStyle='rgba('+palette[this.active].join(',')+',.27)';g.fill()
      g.lineWidth=3;g.strokeStyle='#202431';g.stroke();g.lineWidth=1.5;g.strokeStyle='white';g.stroke()
      for(const p of this.vertices){g.beginPath();g.arc(u(p.x),v(p.y),3.5,0,Math.PI*2);g.fillStyle='white';g.fill();g.strokeStyle='#273447';g.stroke()}
    }
    if(this.hover && !this.space && ['brush','eraser'].includes(this.tool)) {
      const {x,y}=this.hover
      g.beginPath();g.arc(u(Math.floor(x)+.5),v(Math.floor(y)+.5),this.brush*z/2,0,Math.PI*2)
      g.lineWidth=3;g.strokeStyle='#19212da0';g.stroke()
      g.lineWidth=1.4;g.strokeStyle='#fff';g.stroke()
    }
    this.events.view(z)
  }
  snapshot(){return {labels:this.labels.slice(),reasons:this.reasons.slice(),document:structuredClone(this.document)}}
  commit(before) {
    this.frames.push(before);this.future=[]
    if(this.frames.length>Math.min(65,Math.floor(96*1024*1024/(this.labels.length*2))))this.frames.shift()
    this.refresh();this.events.changed()
  }
  undo(redo=false){
    if(this.drag)return
    const from=redo?this.future:this.frames,to=redo?this.frames:this.future
    if(!from.length)return
    to.push(this.snapshot());Object.assign(this,from.pop());this.refresh();this.events.changed()
  }
  paint(i,erase=false){
    if(!this.valid[i] || (!erase && this.protect && this.labels[i]!==254))return false
    const label=erase?254:this.active,reason=erase?0:this.reason
    if(this.labels[i]===label && this.reasons[i]===reason)return false
    this.labels[i]=label;this.reasons[i]=reason;return true
  }
  apply(iterate,extra){
    const before=this.snapshot()
    let n=0
    iterate(i=>{if(this.paint(i))n++})
    if(!n){this.events.tip('没有可修改的像元。请检查范围或“保护已标区域”。');return false}
    if(extra)extra(n)
    this.commit(before);return true
  }
  closePath(){
    if(this.vertices.length===0)return
    if(this.vertices.length<3){this.events.tip('多边形至少需要 3 个顶点');return}
    const poly=this.vertices;this.vertices=[]
    this.apply(paint=>polygonPixels(poly,this.w,this.h,paint));this.draw()
  }
  stroke(x,y){
    const d=this.drag, radius=this.brush/2,prev=d.last||{x,y}
    const n=Math.max(1,Math.ceil(Math.hypot(x-prev.x,y-prev.y)/Math.max(.5,radius/2)))
    for(let step=1;step<=n;step++){
      const ax=Math.floor(prev.x+(x-prev.x)*step/n),ay=Math.floor(prev.y+(y-prev.y)*step/n)
      for(let row=Math.max(0,Math.ceil(ay-radius));row<=Math.min(this.h-1,ay+radius);row++){
        const reach=Math.floor(Math.sqrt(radius**2-(row-ay)**2))
        for(let col=Math.max(0,ax-reach);col<=Math.min(this.w-1,ax+reach);col++)
          if(this.paint(row*this.w+col,d.erase))d.edited=true
      }
    }
    d.last={x,y}
    if(!this.redraw)this.redraw=requestAnimationFrame(()=>{this.redraw=0;this.refresh()})
  }
  coords(e){return {x:(e.offsetX-this.ox)/this.z,y:(e.offsetY-this.oy)/this.z}}
  down(e){
    if(!this.document || this.drag || this.events.locked())return
    this.canvas.focus({preventScroll:true})
    if(e.altKey && e.button===0){
      e.preventDefault()
      this.events.inspect?.(this.coords(e))
      return
    }
    if(this.space || this.tool==='hand'||e.button===1){
      this.drag={pan:true,x:e.offsetX-this.ox,y:e.offsetY-this.oy};this.canvas.setPointerCapture(e.pointerId)
      this.canvas.style.cursor='grabbing';return
    }
    if(e.button!==0 && !(this.tool==='ai'&&e.button===2))return
    const p=this.coords(e),x=Math.floor(p.x),y=Math.floor(p.y),i=y*this.w+x
    if(this.tool==='polygon'){
      const q={x:clamp(p.x,0,this.w),y:clamp(p.y,0,this.h)},first=this.vertices[0],last=this.vertices.at(-1)
      if(first && this.vertices.length>=3 && Math.hypot(q.x-first.x,q.y-first.y)*this.z<6){this.closePath();return}
      if(!last || Math.hypot(q.x-last.x,q.y-last.y)*this.z>1)this.vertices.push(q)
      this.events.undoState();this.draw();return
    }
    if(x<0||y<0||x>=this.w||y>=this.h)return
    if(this.tool==='issue'){this.events.issue(x,y);return}
    if(!this.valid[i]){this.events.tip('原影像无效像元已锁定');return}
    if(this.tool==='ai'){this.events.point(x,y,e.button===2);return}
    if(this.tool==='fill'){
      if(this.active===255){this.events.tip('忽略区需明确勾画，请使用多边形或画笔');return}
      if(this.protect && this.labels[i]!==254){this.events.tip('此处已标注，受保护');return}
      const cells=region(i,this.w,this.labels,this.reasons,this.valid)
      this.events.fill(cells);return
    }
    this.drag={before:this.snapshot(),erase:this.tool==='eraser',edited:false}
    this.canvas.setPointerCapture(e.pointerId);this.stroke(p.x,p.y)
  }
  move(e){
    if(!this.document)return
    if(this.drag?.pan){this.ox=e.offsetX-this.drag.x;this.oy=e.offsetY-this.drag.y;this.fitted=false}
    const p=this.coords(e)
    this.hover=p;this.events.hover(p)
    if(this.drag&&!this.drag.pan)this.stroke(p.x,p.y)
    this.draw()
  }
  up(){
    if(!this.drag)return
    const d=this.drag;this.drag=null
    if(d.edited)this.commit(d.before)
    else if(!d.pan&&!d.erase&&this.protect)this.events.tip('未修改像元；已标区域受保护')
    this.cursor()
  }
  cursor(){this.canvas.style.cursor=this.space||this.tool==='hand'?'grab':'crosshair'}
}
