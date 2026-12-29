import {reviewProposal} from './vision-review.js'

const $=id=>document.getElementById(id)
const prefKey='geolabel.vision.config.v1'
const shortNames={openai:'OpenAI',qwen:'通义千问',gemini:'Gemini',anthropic:'Claude',doubao:'豆包',glm:'智谱 GLM',local:'本机服务'}
const providerCodes={openai:'GPT',qwen:'千问',gemini:'G',anthropic:'C',doubao:'豆包',glm:'GLM',local:'PC'}
const colors={openai:'#75e6c4',qwen:'#b6a7ff',gemini:'#8abfff',anthropic:'#f8ad83',doubao:'#83d8ff',glm:'#9fcbfe',local:'#b6c5d7'}
const megabytes=n=>(n/1048576).toFixed(2)+' MiB'

export function visionStudio(deps){
  const {b,api,tileUrl,decode,icon,esc,fmt,flush,revision,tip,download,setView}=deps
  const dialog=$('visionWindow'),body=$('visionBody'),foot=$('visionActions'),notice=$('visionNotice')
  // Secrets are scoped to their provider and this page; never include them in persisted preferences.
  const credentials=new Map()
  let providers=[],selected,configs={},target=64,guidance='',lastTile=null,inFlight=false
  let prefs={}
  try{ prefs=JSON.parse(localStorage.getItem(prefKey))||{} }catch{}
  function notify(message='',error=false){
    notice.textContent=message;notice.hidden=!message;notice.classList.toggle('error',error)
  }
  function close(){
    if(inFlight)return
    dialog.close();body.replaceChildren();foot.replaceChildren();notify()
  }
  function layout(stage,title,subtitle,html,buttons){
    dialog.dataset.stage=stage
    $('visionTitle').textContent=title;$('visionSubtitle').textContent=subtitle
    body.innerHTML=html;foot.innerHTML=buttons
    body.scrollTop=0;notify()
    if(!dialog.open)dialog.showModal()
    dialog.scrollTop=0
  }
  function action(label,id,primary=false,sym=''){
    return `<button type="button" id="${id}" class="${primary?'primary':''}">${sym?icon(sym):''}${label}</button>`
  }
  async function task(message,fn){
    if(inFlight)return
    inFlight=true;dialog.classList.add('waiting');$('visionClose').disabled=true
    body.inert=true;foot.inert=true
    notify(message)
    try{await fn()}catch(e){notify(e.message,true)}
    finally{
      inFlight=false;dialog.classList.remove('waiting');$('visionClose').disabled=false
      body.inert=false;foot.inert=false
    }
  }
  $('visionClose').onclick=close
  dialog.oncancel=e=>{e.preventDefault();close()}
  function selectedProvider(){return providers.find(p=>p.id===selected)}
  function current(){
    const p=selectedProvider(),c=configs[selected]
    return {provider:selected,model:c.model.trim(),local_base:p.local?c.base.trim():''}
  }
  function auth(){
    const p=selectedProvider(),c=configs[selected]
    if(p.local)return {auth:'local'}
    if(c.env&&p.configured)return {auth:'env'}
    const key=credentials.get(selected)
    if(!key)throw Error('请先在模型中心选择密钥来源或填写该厂商的 API Key。')
    return {auth:'manual',api_key:key}
  }
  function persist(){
    const models={}
    for(const [id,c] of Object.entries(configs)){
      const v=c.model.trim()
      if(/^[a-zA-Z0-9][\w.:/@-]{0,191}$/.test(v)&&! /^(sk-|AIza|agt_codex_)/i.test(v))models[id]={model:v,env:c.env}
    }
    const base=configs.local.base.trim()
    if(models.local&&/^http:\/\/127\.0\.0\.1:\d{1,5}\/v1\/?$/.test(base))models.local.base=base
    prefs={selected,models,target}
    try{localStorage.setItem(prefKey,JSON.stringify(prefs))}catch{}
  }
  function requireModel(){
    const cfg=current()
    if(/^(sk-|AIza|agt_codex_|Bearer )/i.test(cfg.model))throw Error('模型栏请填写模型 ID，不要在此粘贴密钥。')
    if(!/^[a-zA-Z0-9][\w.:/@-]{0,191}$/.test(cfg.model))throw Error('请填写有效的模型或接入点 ID。')
    if(selected==='local'&&!/^http:\/\/127\.0\.0\.1:[1-9]\d{0,4}\/v1\/?$/.test(cfg.local_base))throw Error('仅支持 http://127.0.0.1:端口/v1。')
    return cfg
  }
  function tryAction(fn){
    return ()=>{try{notify();fn()}catch(e){notify(e.message,true)}}
  }
  function configPanel(){
    const p=selectedProvider(),c=configs[selected]
    layout('config','模型中心','配置整图判读服务 · 点选分割仍使用本机 SlimSAM',
      `<div class="configGrid"><nav aria-label="模型服务商">${providers.map(o=>`<button data-provider="${o.id}" class="vendor ${o.id===selected?'active':''}" aria-pressed="${o.id===selected}">
        <span class="vendorIcon" style="--vendor:${colors[o.id]}">${providerCodes[o.id]}</span><span>${shortNames[o.id]}</span>
        ${o.id===selected?icon('check'):''}</button>`).join('')}</nav>
      <div class="configFields">
        <div class="vRow"><h3>${esc(p.name)}</h3><span class="vBadge">${p.local?'回环接口':'官方 API'}</span></div>
        <p class="vHint">${esc(p.hint)}</p>
        <label>模型 / 接入点 ID<input id="vModel" type="text" spellcheck="false" maxlength="192" value="${esc(c.model)}"></label>
        ${p.local?`<label>本机服务地址<input id="vBase" value="${esc(c.base)}" spellcheck="false"></label>
          <p class="vHint">服务需支持 Chat Completions 和多图输入。不会携带任何厂商密钥。</p>`:
        `<div class="vRow"><span>密钥来源</span>${p.configured?`<span class="vBadge">已检测到环境变量</span>`:''}</div>
        <div class="vAuth"><label><input type="radio" name="vAuth" value="env" ${p.configured?'':'disabled'} ${c.env?'checked':''}>本机环境变量</label>
        <label><input type="radio" name="vAuth" value="manual" ${c.env?'':'checked'}>临时填写</label></div>
        <div id="vEnv" ${c.env?'':'hidden'}><code>${esc(p.env)}</code><span>仅服务端读取，不显示密钥</span></div>
        <div id="vKeyBox" ${c.env?'hidden':''}><div class="row"><input type="password" id="vKey" aria-label="API Key" placeholder="粘贴该厂商的 API Key" autocomplete="new-password" maxlength="2048"><button id="forgetKey" class="flat">清除</button></div>
        <small>只保留在当前页面内存，刷新后需重填。也可配置 ${esc(p.env)}。</small></div>`}
        <div class="vEndpoint">${icon('hard-drive')}<span id="vDestination"></span></div>
        <div class="probeBox"><div class="vRow"><b>双图识别测试</b>${action('测试连接','probe')}</div>
        <p class="vHint">单次请求只发送两张合成色块图，不发送项目影像。${p.local?'请确认本机服务的实际部署。':'调用可能计费。'}</p></div>
      </div></div>`,
      `${action('保存设置','vSave')}<span class="spacer"></span>${action('下一步 · 整图预标注','vPrepare',true,'scan-search')}`)
    function endpoint(){
      let text=p.local?c.base:p.endpoint
      if(p.id==='gemini')text=text.replace('/'+p.model+':','/'+c.model+':')
      $('vDestination').textContent=text
    }
    endpoint()
    body.querySelector('.vendor.active')?.scrollIntoView({block:'nearest',inline:'nearest'})
    $('vModel').oninput=e=>{notify();c.model=e.target.value;endpoint()}
    if(p.local)$('vBase').oninput=e=>{notify();c.base=e.target.value;endpoint()}
    else{
      $('vKey').value=credentials.get(selected)||''
      $('vKey').oninput=e=>{credentials.set(selected,e.target.value.trim());notify()}
      $('forgetKey').onclick=()=>{credentials.delete(selected);$('vKey').value='';notify('当前厂商的临时密钥已清除。')}
      for(const radio of body.querySelectorAll('[name=vAuth]'))radio.onchange=()=>{
        c.env=radio.value==='env';$('vKeyBox').hidden=c.env;$('vEnv').hidden=!c.env;notify()
      }
    }
    for(const el of body.querySelectorAll('[data-provider]'))el.onclick=()=>{selected=el.dataset.provider;configPanel()}
    $('probe').onclick=tryAction(()=>{
      const params={...requireModel(),...auth(),confirm:'synthetic-test'}
      task('正在验证双图输入与 JSON 输出，请稍候…',async()=>{
        await api('/api/vlm/probe',params)
        notify('测试通过：两张合成图均识别正确。该测试不评价遥感分类精度。')
      })
    })
    $('vSave').onclick=tryAction(()=>{requireModel();persist();close();tip('已保存模型与接口设置，未保存密钥')})
    $('vPrepare').disabled=!b.document
    $('vPrepare').onclick=tryAction(()=>{requireModel();persist();prepare()})
  }

  function prepare(){
    if(!b.document){configPanel();return}
    const p=selectedProvider(),m=b.meta
    layout('prepare','整图预标注',`${m.id} · ${b.w} × ${b.h} · ${m.practice?'教学练习片':'当前图块'}`,
    `<div class="prepGrid">
      <div><img class="prepScene" src="${b.picture.src}" alt="当前图块的显示合成图">
        <div class="vRow vHint"><span>显示波段 ${m.bands.join(' / ')}</span><span>${m.stretch?'2–98% 拉伸':'直显'}</span></div></div>
      <div><div class="vRow"><b>视觉模型</b>${action('更换','vSwitch')}</div>
        <div class="vSelected">${shortNames[selected]}<br><span>${esc(current().model)}</span></div>
        <label>目标分区数</label><div class="vDensity">${[[36,'粗分'],[64,'标准'],[100,'精细']].map(([n,t])=>`<button data-target="${n}" class="${n===target?'active':''}">${t} · ${n}</button>`).join('')}</div>
        <p class="vHint">先在本机沿影像边缘划分区域，再按编号判读。实际数量可能略有差异。</p>
        <label>补充判读信息（选填）<textarea id="vGuidance" rows="3" maxlength="1000" placeholder="如：已核验的波段含义、季节、容易混淆的地物。不填也可使用内置判读规则。">${esc(guidance)}</textarea></label>
      </div></div>
      <div class="vNote">${icon('shield-check')}<span>下一步只在本机生成预览。模型不会收到原始 GeoTIFF、地理坐标或已有标签。补充信息会随指令发送，请勿填写密钥或隐私。</span></div>`,
      `${action('模型中心','vBack')}${$('resumeReview').hidden?'':action('上次候选','vResume')}<span class="spacer"></span>${action('生成本机预览','vPreview',true,'scan-eye')}`)
    $('vGuidance').oninput=e=>guidance=e.target.value
    $('vBack').onclick=$('vSwitch').onclick=configPanel
    if($('vResume'))$('vResume').onclick=resume
    for(const el of body.querySelectorAll('[data-target]'))el.onclick=()=>{
      target=+el.dataset.target
      for(const item of body.querySelectorAll('[data-target]'))item.classList.toggle('active',item===el)
    }
    $('vPreview').onclick=()=>task('正在本机划分区域、制作编号参考图…',async()=>{
      const cfg=requireModel()
      await flush()
      const packet=await api(tileUrl('/vlm/preview'),{...cfg,target,guidance,revision:revision()})
      persist();preview(packet)
    })
  }

  function preview(packet){
    const p=selectedProvider()
    let ready=true
    try{auth()}catch{ready=false}
    const toPNG=i=>'data:image/png;base64,'+packet.images[i]
    layout('preview','检查发送内容',`${b.meta.id} · ${packet.count} 个分区 · ${fmt(packet.pending)} 个未标像元`,
      `<div class="vRow previewModel"><div><b>${shortNames[selected]}　·　${esc(current().model)}</b><div class="vHint">${esc(packet.endpoint)}</div></div><button id="vSetup">模型设置</button></div>
      <div class="vPair">${['显示合成图','编号参考图'].map((title,i)=>`<figure><img id="pair${i}" src="${toPNG(i)}" alt="${title}" title="点击放大">
      <figcaption>图 ${i+1}　${title}<button class="flat" data-png="${i}">${icon('download')}PNG</button></figcaption></figure>`).join('')}</div>
      <details class="vDisclosure"><summary>查看模型实际指令 · 六类判读、待判与输出格式</summary><pre>${esc(packet.prompt)}</pre>
        ${action('复制判读指令','copyPrompt',false,'copy')}</details>
      <details class="vDisclosure" id="manualReply"><summary>手动导入模型回复 · 无需 API Key</summary>
        <p class="vHint">使用同一预览的两张 PNG 和上方指令，按图 1、图 2 顺序交给有权限使用的视觉助手。把结果贴回此处，本机只解析编号，不会联网。</p>
        <textarea id="vReply" rows="3" maxlength="65536" placeholder='{"regions":[[1,0,0,"high"],[2,254,0,"low"]]}'></textarea>
        ${action('解析并复核','parseReply')}</details>
      <div class="vNote ${p.local?'':'attention'}">${icon('info')}<span>${p.local?'将调用本机模型服务，请确认它不会转发数据。':'发送将把本页两张 PNG 和指令交给所选厂商，可能计费。请先确认影像授权。'}图片共 ${megabytes(packet.size)}。新候选替换上次候选，不改已有标注。</span></div>
      <label class="consent"><input type="checkbox" id="vConsent" ${ready?'':'disabled'}>${ready?'已核对发送内容，允许这一次调用':'尚未配置密钥。也可以手动导入视觉助手的回复。'}</label>`,
      `${action('上一步','vBack')}<span class="spacer"></span>${action(ready?'发送并预标注':'配置密钥','vRun',true,'sparkles')}`)
    $('vBack').onclick=prepare;$('vSetup').onclick=configPanel
    $('copyPrompt').onclick=async()=>{
      try{await navigator.clipboard.writeText(packet.prompt);notify('已复制当前实际指令。')}
      catch{notify('浏览器不允许自动复制，请手动选择上方指令。',true)}
    }
    for(const el of body.querySelectorAll('[data-png]'))el.onclick=()=>download(toPNG(+el.dataset.png),'view-'+(+el.dataset.png+1)+'.png')
    for(const el of body.querySelectorAll('.vPair img'))el.onclick=()=>el.closest('figure').classList.toggle('enlarged')
    function run(mode){
      let extra={}
      if(mode==='send-pair'){
        if(!$('vConsent').checked)return
        extra={...current(),...auth()}
      }
      if(mode==='parse-only')extra.response=$('vReply').value
      task(mode==='send-pair'?'模型正在判读。请求已提交，请勿重复调用或关闭网页…':'正在本机校验编号、类别与影像网格…',async()=>{
        try{
          const r=await api(tileUrl('/vlm/run'),{...extra,confirm:mode,token:packet.token})
          $('resumeReview').hidden=false
          review(r)
        }catch(e){
          if(mode==='send-pair'){prepare();throw Error(e.message+' 未自动重试；重新发送前请核对调用记录。')}
          throw e
        }
      })
    }
    $('parseReply').onclick=()=>run('parse-only')
    if(ready){
      $('vRun').disabled=true
      $('vConsent').onchange=()=>$('vRun').disabled=!$('vConsent').checked
      $('vRun').onclick=tryAction(()=>run('send-pair'))
    }else $('vRun').onclick=configPanel
  }
  function review(result){
    reviewProposal({...deps,close,layout,action,notify},result.proposal,decode(result.ids))
  }
  function resume(){
    return task('正在读取本机候选…',async()=>{
      await flush()
      const result=await api(tileUrl('/vlm/proposal'))
      if(!result.proposal){$('resumeReview').hidden=true;prepare();notify('尚无待复核的候选。');return}
      review(result)
    })
  }
  async function open(stage){
    if(dialog.open)return
    layout('loading','视觉预标注','本机工作区','<div class="vLoading">正在读取接口配置…</div>','')
    try{
      if(lastTile!==tileUrlSafe()){guidance='';lastTile=tileUrlSafe()}
      if(!providers.length){
        const result=await api('/api/vlm/providers')
        providers=result.providers
        selected=providers.find(p=>p.id===prefs.selected)?.id||providers.find(p=>p.configured)?.id||'qwen'
        target=[36,64,100].includes(prefs.target)?prefs.target:64
        for(const p of providers){
          const old=prefs.models?.[p.id]||{}
          configs[p.id]={model:old.model||p.model,env:p.configured&&old.env!==false,base:p.local?(old.base||p.endpoint):''}
        }
      }else selected=providers.find(p=>p.id===prefs.selected)?.id||selected
      if(!dialog.open)return
      if(stage==='review')await resume()
      else if(stage==='prepare')prepare()
      else configPanel()
    }catch(e){notify(e.message,true)}
  }
  function tileUrlSafe(){return b.meta?tileUrl():null}
  return {open}
}
