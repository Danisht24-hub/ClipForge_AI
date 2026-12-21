(() => {
  const dialog = document.getElementById('release-panel');
  if (!dialog || typeof dialog.showModal !== 'function') return;
  let previous = null;
  document.querySelectorAll('[data-release]').forEach(link => {
    link.addEventListener('click', event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button !== 0) return;
      event.preventDefault();
      previous = link;
      if (!dialog.open) dialog.showModal();
    });
  });
  dialog.querySelector('[data-close]').addEventListener('click', () => dialog.close());
  dialog.addEventListener('click', event => {
    if (event.target !== dialog) return;
    const rect = dialog.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right ||
        event.clientY < rect.top || event.clientY > rect.bottom) dialog.close();
  });
  dialog.addEventListener('close', () => {
    if (previous?.isConnected) previous.focus();
    previous = null;
  });
})();

(() => {
  if (!('IntersectionObserver' in window) ||
      window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  const elements = document.querySelectorAll('.motion');
  const observer = new IntersectionObserver(entries => {
    entries.forEach(entry => {
      if (entry.isIntersecting) {
        entry.target.classList.add('in-view');
        observer.unobserve(entry.target);
      }
    });
  }, {rootMargin:'0px 0px -35px 0px', threshold:0.03});
  document.documentElement.classList.add('motion-enabled');
  elements.forEach(element => observer.observe(element));
})();

/* Decorative layers do not capture input, fetch resources, or track visitors. */
(() => {
  const rail = document.createElement('div');
  rail.className = 'cinema-rail';
  rail.setAttribute('aria-hidden', 'true');
  document.body.prepend(rail);
  const reduce = window.matchMedia('(prefers-reduced-motion: reduce)');
  const finePointer = window.matchMedia('(hover: hover) and (pointer: fine)');
  const glow = document.createElement('div');
  glow.className = 'cinema-glow';
  glow.setAttribute('aria-hidden', 'true');
  document.body.prepend(glow);
  const releaseDialog=document.getElementById('release-panel');
  const dialogGlow=document.createElement('div');
  dialogGlow.className='cinema-glow dialog-glow';
  dialogGlow.setAttribute('aria-hidden','true');
  if(releaseDialog){releaseDialog.prepend(dialogGlow);releaseDialog.addEventListener('close',()=>dialogGlow.classList.remove('is-active'))}
  const clearGlow=()=>{glow.classList.remove('is-active');dialogGlow.classList.remove('is-active')};
  let pending = false;
  const update = () => {
    pending = false;
    const scroll = reduce.matches ? 0 : window.scrollY;
    const travel = Math.min(74, Math.max(0, scroll * .075));
    document.documentElement.style.setProperty('--film-travel', travel + 'px');
    document.documentElement.style.setProperty('--film-travel-back', (-travel * .7) + 'px');
  };
  const schedule = () => {
    if (!pending) { pending = true; requestAnimationFrame(update); }
  };
  window.addEventListener('scroll', schedule, {passive:true});
  reduce.addEventListener('change', () => { schedule(); clearGlow(); });
  finePointer.addEventListener('change',clearGlow);
  window.addEventListener('pointermove', event => {
    if (reduce.matches || !finePointer.matches || event.pointerType==='touch') { clearGlow(); return; }
    const active=releaseDialog?.open?dialogGlow:glow;
    const inactive=active===glow?dialogGlow:glow;
    inactive.classList.remove('is-active');
    active.style.setProperty('--glow-x', event.clientX + 'px');
    active.style.setProperty('--glow-y', event.clientY + 'px');
    active.classList.add('is-active');
  }, {passive:true});
  document.documentElement.addEventListener('pointerleave',clearGlow);
  schedule();
})();

(() => {
  const timeline = document.querySelector('.hero-timeline');
  if (!timeline) return;
  const replay = timeline.querySelector('.timeline-replay');
  const reduce = window.matchMedia('(prefers-reduced-motion: reduce)');
  let frame = null;
  const play = () => {
    timeline.classList.remove('timeline-playing');
    if (frame !== null) cancelAnimationFrame(frame);
    if (reduce.matches) return;
    frame = requestAnimationFrame(() => {
      frame = requestAnimationFrame(() => {
        frame = null;
        if (!reduce.matches) timeline.classList.add('timeline-playing');
      });
    });
  };
  const preferenceChanged = () => {
    replay.hidden = reduce.matches;
    if (reduce.matches) timeline.classList.remove('timeline-playing');
    else play();
  };
  replay.addEventListener('click', play);
  reduce.addEventListener('change', preferenceChanged);
  preferenceChanged();
})();

/* Original procedural film sculpture. No external libraries, network calls,
   borrowed geometry or third-party artwork. 2D canvas projects a twisting
   three-dimensional strip with depth sorting, lighting and perforations. */
(() => {
  const stage = document.querySelector('.motion-stage');
  if (!stage) return;
  const canvas = stage.querySelector('canvas');
  const toggle = stage.querySelector('.motion-toggle');
  const ctx = canvas.getContext('2d');
  if (!ctx) return;
  const reduce = matchMedia('(prefers-reduced-motion: reduce)');
  const clamp = (n,a,b) => Math.min(b, Math.max(a,n));
  const lerp = (a,b,t) => a+(b-a)*t;
  const mix = (a,b,t) => a.map((v,i)=>Math.round(lerp(v,b[i],t)));
  const rgb = a => `rgb(${a.join(',')})`;
  const paper = [255,248,231];
  const forest = [41,70,52], dark = [23,30,25], sage = [123,133,110];
  const maxSegments = 144;
  let w=0,h=0,dpr=1, active=true, paused=false, raf=0, last=0, elapsed=0;
  let pointerX=0,pointerY=0,targetX=0,targetY=0;
  let scrollPhase=0, targetScroll=0;
  let frameCount=0;
  const polygon = (pts,fill,line) => {
    ctx.beginPath();ctx.moveTo(pts[0].x,pts[0].y);
    for (let i=1;i<pts.length;i++) ctx.lineTo(pts[i].x,pts[i].y);
    ctx.closePath();ctx.fillStyle=fill;ctx.fill();
    if(line){ctx.strokeStyle=line;ctx.lineWidth=.45;ctx.stroke()}
  };
  const line = (a,b,stroke,width=1) => {
    ctx.strokeStyle=stroke;ctx.lineWidth=width;
    ctx.beginPath();ctx.moveTo(a.x,a.y);ctx.lineTo(b.x,b.y);ctx.stroke();
  };
  function ribbon(phase, options) {
    const N = w < 640 ? 84 : (w < 1000 ? 112 : maxSegments);
    const width = h*options.width;
    const zScale = h*.36;
    const projection = 5*h;
    const center = t => {
      const a= t*Math.PI*2;
      return {
        x: (t-.5)*w*1.11 + Math.sin(a+phase)*w*.035 + pointerX*w*.018,
        y: h*(options.y-.5) + Math.sin(a*1.22+phase)*h*.19
          + Math.sin(a*2.24-phase*.6)*h*.075 + pointerY*h*.045,
        z: Math.sin(a*1.38-phase+.6)*zScale
      };
    };
    const sample = t => {
      const c = center(t), p = center(t+.001);
      const dx=p.x-c.x, dy=p.y-c.y, magnitude=Math.hypot(dx,dy)||1;
      const twist = aTwist(t);
      return {c, nx:-dy/magnitude*Math.cos(twist), ny:dx/magnitude*Math.cos(twist),
        nz:Math.sin(twist), twist};
    };
    const aTwist = t => Math.sin(t*Math.PI*3.45+phase*.74)*1.30 + .18*Math.sin(t*Math.PI*2-phase);
    const project = (s,v) => {
      const q=(v-.5)*width;
      const z=s.c.z+s.nz*q;
      const p=projection/(projection-z);
      return {x:w*.5+(s.c.x+s.nx*q)*p, y:h*.5+(s.c.y+s.ny*q)*p,z};
    };
    const samples = Array.from({length:N+1},(_,i)=>sample(i/N));
    const sections = Array.from({length:N},(_,i)=>({i,depth:(samples[i].c.z+samples[i+1].c.z)/2}));
    sections.sort((a,b)=>a.depth-b.depth);
    for (const {i} of sections) {
      const a=samples[i], b=samples[i+1];
      const quad = (v1,v2) => [project(a,v1), project(b,v1), project(b,v2), project(a,v2)];
      const sheen = clamp(.56 + Math.cos((a.twist+b.twist)*.5 + .7)*.40,0,1);
      const light = mix(forest,sage,sheen*.87);
      const edge = mix(dark,forest,sheen*.9);
      const centerColor = mix(light,paper,.15);
      const highlight = mix(light,paper,.43* Math.pow(sheen,3));
      polygon(quad(0,1),rgb(edge),rgb(edge));
      polygon(quad(.13,.87),rgb(centerColor),rgb(centerColor));
      polygon(quad(.18,.30),rgb(highlight),rgb(highlight));
      polygon(quad(.31,.74),rgb(light),rgb(light));
      polygon(quad(.76,.83),rgb(mix(light,paper,.18)),rgb(mix(light,paper,.18)));
      line(project(a,.025),project(b,.025),rgb(mix(edge,paper,.20)),.8);
      line(project(a,.975),project(b,.975),rgb(mix(edge,paper,.22)),.8);
      // Each aperture is assembled segment-by-segment so it bends with the strip.
      if (i%5===1 || i%5===2 || i%5===3) {
        const aperture = rgb(mix(paper,sage,.06));
        polygon(quad(.034,.098),aperture,aperture);
        polygon(quad(.902,.966),aperture,aperture);
      }
      if(i%11===0) line(project(a,.32),project(a,.74),rgb(mix(light,dark,.14)),.7);
    }
  }
  function render() {
    if (!w||!h) return;
    ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,w,h);
    const phase = elapsed*.55 + scrollPhase*.004;
    ctx.save();
    ctx.globalAlpha=.20;
    ribbon(phase+2.25,{width:.28,y:.42});
    ctx.restore();
    ctx.save();
    ctx.globalAlpha=.96;
    ribbon(phase,{width:.44,y:.55});
    ctx.restore();
    frameCount++;
    canvas.dataset.frame=String(frameCount);
  }
  function resize() {
    const r=stage.getBoundingClientRect();
    w=Math.round(r.width);h=Math.round(r.height);
    dpr=Math.min(devicePixelRatio||1,1.5);
    canvas.width=Math.max(1,Math.round(w*dpr));canvas.height=Math.max(1,Math.round(h*dpr));
    render();
  }
  function refreshButton() {
    toggle.hidden=reduce.matches;
    toggle.textContent=paused?'Resume motion':'Pause motion';
    document.body.classList.toggle('motion-paused',paused);
    toggle.setAttribute('aria-pressed',String(paused));
  }
  function canRun() {
    return active && !paused && !reduce.matches && !document.hidden &&
      !document.querySelector('dialog[open]');
  }
  function tick(time) {
    raf=0;
    if(!canRun()){last=0;return;}
    if(last && time-last<30){raf=requestAnimationFrame(tick);return;}
    const dt=last?Math.min((time-last)/1000,.08):0;
    last=time;elapsed+=dt;
    pointerX=lerp(pointerX,targetX,.08);pointerY=lerp(pointerY,targetY,.08);
    scrollPhase=lerp(scrollPhase,targetScroll,.075);
    render();raf=requestAnimationFrame(tick);
  }
  function sync() {
    if(!canRun()){if(raf)cancelAnimationFrame(raf);raf=0;last=0;return;}
    if(!raf){last=0;raf=requestAnimationFrame(tick)}
  }
  toggle.addEventListener('click',()=>{paused=!paused;refreshButton();sync()});
  window.addEventListener('pointermove',e=>{
    const r=stage.getBoundingClientRect();
    targetX=clamp((e.clientX-r.left-r.width/2)/(r.width/2),-1,1);
    targetY=clamp((e.clientY-r.top-r.height/2)/(r.height/2),-1,1);
  },{passive:true});
  document.documentElement.addEventListener('pointerleave',()=>{targetX=0;targetY=0});
  window.addEventListener('scroll',()=>{targetScroll=window.scrollY},{passive:true});
  document.addEventListener('visibilitychange',sync);
  reduce.addEventListener('change',()=>{
    if(reduce.matches){pointerX=pointerY=scrollPhase=elapsed=0;render()}
    refreshButton();sync();
  });
  if('ResizeObserver' in window)new ResizeObserver(resize).observe(stage);
  else window.addEventListener('resize',resize);
  if('IntersectionObserver' in window)new IntersectionObserver(entries=>{active=entries[0].isIntersecting;sync()}).observe(stage);
  const dialog=document.getElementById('release-panel');
  if(dialog)new MutationObserver(sync).observe(dialog,{attributes:true,attributeFilter:['open']});
  resize();stage.classList.add('motion-ready');refreshButton();sync();
  const words=document.querySelector('.motion-words');
  if(words){
    words.classList.add('word-motion-ready');
    if('IntersectionObserver' in window)new IntersectionObserver(entries=>words.classList.toggle('words-offscreen',!entries[0].isIntersecting)).observe(words);
    const syncWords=()=>words.classList.toggle('words-suspended',document.hidden||Boolean(document.querySelector('dialog[open]')));
    document.addEventListener('visibilitychange',syncWords);
    if(dialog)new MutationObserver(syncWords).observe(dialog,{attributes:true,attributeFilter:['open']});
    syncWords();
  }
})();

/* Navigation stays available on upward scrolling and keyboard focus.
   Motion preferences are honored, no navigation is intercepted. */
(() => {
  const header=document.querySelector('header');
  if(!header)return;
  const reduce=matchMedia('(prefers-reduced-motion: reduce)');
  const fine=matchMedia('(hover: hover) and (pointer: fine)');
  let previous=Math.max(0,window.scrollY), direction=0, pending=false;
  const update=()=>{
    pending=false;
    const y=Math.max(0,window.scrollY), delta=y-previous;
    header.classList.toggle('nav-scrolled',y>20);
    if(reduce.matches||y<85||header.contains(document.activeElement)||document.querySelector('dialog[open]')){
      header.classList.remove('nav-away');direction=0;
    }else if(Math.abs(delta)>1){
      direction=Math.sign(direction)===Math.sign(delta)?direction+delta:delta;
      if(direction>18)header.classList.add('nav-away');
      if(direction< -12)header.classList.remove('nav-away');
    }
    previous=y;
  };
  const schedule=()=>{if(!pending){pending=true;requestAnimationFrame(update)}};
  window.addEventListener('scroll',schedule,{passive:true});
  header.addEventListener('focusin',()=>header.classList.remove('nav-away'));
  reduce.addEventListener('change',schedule);schedule();
  document.querySelectorAll('.btn').forEach(btn=>{
    const reset=()=>{btn.style.removeProperty('--magnet-x');btn.style.removeProperty('--magnet-y')};
    btn.addEventListener('pointermove',e=>{
      if(reduce.matches||!fine.matches||e.pointerType!=='mouse'){reset();return}
      const r=btn.getBoundingClientRect();
      const x=Math.max(-5,Math.min(5,(e.clientX-r.left-r.width/2)*.09));
      const y=Math.max(-3,Math.min(3,(e.clientY-r.top-r.height/2)*.12));
      btn.style.setProperty('--magnet-x',x+'px');btn.style.setProperty('--magnet-y',y+'px');
    },{passive:true});
    btn.addEventListener('pointerleave',reset);btn.addEventListener('focus',reset);
    reduce.addEventListener('change',reset);
  });
})();

/* Animate the words separately as each full-width heading enters the viewport.
   Text is never hidden if scripting or the observer is unavailable. */
(() => {
  const titles=[...document.querySelectorAll('[data-kinetic-heading]')];
  if(!titles.length||!('IntersectionObserver' in window))return;
  const reduce=matchMedia('(prefers-reduced-motion: reduce)');
  let observer=null;
  function configure(){
    if(observer)observer.disconnect();
    if(reduce.matches){
      titles.forEach(t=>t.classList.remove('kinetic-ready','heading-in-view'));
      return;
    }
    observer=new IntersectionObserver(entries=>{
      entries.forEach(entry=>{
        if(entry.isIntersecting){
          entry.target.classList.add('heading-in-view');
          observer.unobserve(entry.target);
        }
      });
    },{threshold:.22});
    titles.forEach(t=>{
      if(t.classList.contains('heading-in-view'))return;
      t.classList.add('kinetic-ready');observer.observe(t);
    });
  }
  reduce.addEventListener('change',configure);
  configure();
})();

/* Endless workflow wheel. The wheel captures scrolling only inside its bounds;
   arrow controls, keyboard navigation, and horizontal phone swipes work too. */
(() => {
  const exp=document.querySelector('.workflow-experience');
  if(!exp)return;
  const ui=exp.querySelector('.wheel-interface'), wheel=exp.querySelector('.workflow-wheel'),
    nodes=[...wheel.querySelectorAll('[data-wheel-step]')], panels=[...exp.querySelectorAll('[data-flow-panel]')];
  if(nodes.length!==5||panels.length!==5)return;
  let position=0,lastWheel=0,wheelDelta=0,touch=null,swiped=false;
  const count=nodes.length,labels=nodes.map(n=>n.querySelector('strong').textContent);
  const mod=(n,m)=>((n%m)+m)%m;
  const refresh=()=>{
    const current=mod(position,count);
    nodes.forEach((node,i)=>{
      node.style.setProperty('--angle',(i-position)*360/count+'deg');
      if(i===current)node.setAttribute('aria-current','step');else node.removeAttribute('aria-current');
    });
    panels.forEach((panel,i)=>panel.hidden=i!==current);
    wheel.querySelector('.wheel-index').textContent=String(current+1).padStart(2,'0')+' / '+String(count).padStart(2,'0');
    wheel.querySelector('.wheel-current').textContent=labels[current];
  };
  const move=delta=>{position+=delta;refresh()};
  const go=i=>{
    const current=mod(position,count);
    let delta=mod(i-current,count);
    if(delta>count/2)delta-=count;
    move(delta);
  };
  nodes.forEach((node,i)=>{node.addEventListener('focus',()=>{if(mod(position,count)!==i)go(i)});node.addEventListener('click',e=>{if(swiped){e.preventDefault();swiped=false;return}if(mod(position,count)!==i)go(i)})});
  exp.querySelectorAll('[data-wheel-change]').forEach(btn=>btn.addEventListener('click',()=>move(Number(btn.dataset.wheelChange))));
  wheel.addEventListener('wheel',e=>{
    if(e.ctrlKey)return;
    e.preventDefault();
    wheelDelta+=e.deltaY||e.deltaX;
    const now=performance.now();
    if(Math.abs(wheelDelta)>18 && now-lastWheel>300){
      move(Math.sign(wheelDelta));wheelDelta=0;lastWheel=now;
    }
  },{passive:false});
  wheel.addEventListener('keydown',e=>{
    if(['ArrowDown','ArrowRight','ArrowUp','ArrowLeft','Home','End'].includes(e.key)){
      e.preventDefault();
      if(e.key==='Home')go(0);else if(e.key==='End')go(count-1);else move(['ArrowDown','ArrowRight'].includes(e.key)?1:-1);
    }
  });
  wheel.addEventListener('pointerdown',e=>{if(e.pointerType==='touch'){touch={x:e.clientX,y:e.clientY};swiped=false}},{passive:true});
  wheel.addEventListener('pointerup',e=>{
    if(!touch)return;
    const dx=e.clientX-touch.x,dy=e.clientY-touch.y;touch=null;
    if(Math.abs(dx)>45&&Math.abs(dx)>Math.abs(dy)){swiped=true;move(dx<0?1:-1);setTimeout(()=>{swiped=false},350)}
  },{passive:true});
  wheel.addEventListener('pointercancel',()=>{touch=null;swiped=false});
  refresh();ui.hidden=false;exp.classList.add('wheel-ready');
})();

(() => {
  if(!('IntersectionObserver' in window))return;
  const reduce=matchMedia('(prefers-reduced-motion: reduce)');
  if(reduce.matches)return;
  const targets=document.querySelectorAll('.download-split,.support-contact,[data-support-focus]');
  const obs=new IntersectionObserver(entries=>entries.forEach(entry=>{
    if(!entry.isIntersecting)return;
    const e=entry.target;
    e.classList.add(e.matches('.download-split')?'split-ready':e.matches('.support-contact')?'support-in-view':'support-reveal');
    obs.unobserve(e);
  }),{threshold:.12});
  targets.forEach(e=>obs.observe(e));
})();

/* Editing reel: a three-face perspective carousel with visible controls and
   viewport-paused autoplay. No scroll interception. */
(() => {
  const root=document.querySelector('[data-cut-reel]');if(!root)return;
  const items=[...root.querySelectorAll('[data-cut-scene]')], buttons=[...root.querySelectorAll('[data-cut-select]')], stage=root.querySelector('.reel-stage'), pause=root.querySelector('[data-cut-pause]'), reduce=matchMedia('(prefers-reduced-motion: reduce)');
  let at=0,paused=reduce.matches,visible=false,timer=0,touch=null;
  const mod=n=>(n+items.length)%items.length;
  function render(){
    items.forEach((e,i)=>{let d=mod(i-at);if(d>1)d-=3;e.style.setProperty('--slot',d);e.style.setProperty('--distance',Math.abs(d));e.classList.toggle('is-current',i===at);e.setAttribute('aria-hidden',String(i!==at))});
    buttons.forEach((b,i)=>b.setAttribute('aria-pressed',String(i===at)));root.querySelector('[data-cut-count]').textContent=String(at+1).padStart(2,'0')+' / 03';
  }
  function schedule(){clearInterval(timer);root.classList.toggle('reel-paused',paused||!visible||document.hidden);if(!paused&&visible&&!document.hidden&&!reduce.matches)timer=setInterval(()=>{at=mod(at+1);render()},5300)}
  function select(i){at=mod(i);render();schedule()}
  buttons.forEach((b,i)=>{b.addEventListener('pointerenter',e=>{if(e.pointerType==='mouse'){select(i);clearInterval(timer)}});b.addEventListener('pointerleave',()=>schedule());b.addEventListener('focus',()=>select(i));b.addEventListener('click',()=>select(i))});
  root.querySelectorAll('[data-cut-move]').forEach(b=>b.addEventListener('click',()=>select(at+Number(b.dataset.cutMove))));
  pause.addEventListener('click',()=>{paused=!paused;pause.setAttribute('aria-pressed',String(paused));pause.textContent=paused?'Resume motion':'Pause motion';schedule()});
  stage.addEventListener('pointerdown',e=>{touch={x:e.clientX,y:e.clientY}}, {passive:true});
  stage.addEventListener('pointerup',e=>{if(!touch)return;const dx=e.clientX-touch.x,dy=e.clientY-touch.y;touch=null;if(Math.abs(dx)>45&&Math.abs(dx)>Math.abs(dy))select(at+(dx<0?1:-1))});
  stage.addEventListener('pointercancel',()=>touch=null);
  root.addEventListener('keydown',e=>{if(e.key==='ArrowLeft'||e.key==='ArrowRight'){e.preventDefault();select(at+(e.key==='ArrowRight'?1:-1))}});
  root.addEventListener('focusin',()=>{clearInterval(timer)});root.addEventListener('focusout',()=>setTimeout(()=>{if(!root.contains(document.activeElement))schedule()},0));
  document.addEventListener('visibilitychange',schedule);
  reduce.addEventListener('change',()=>{paused=reduce.matches;pause.textContent=paused?'Resume motion':'Pause motion';pause.setAttribute('aria-pressed',String(paused));schedule()});
  root.classList.add('reel-ready');root.querySelector('.reel-controls').hidden=false;root.querySelector('.reel-footer').hidden=false;pause.textContent=paused?'Resume motion':'Pause motion';pause.setAttribute('aria-pressed',String(paused));render();
  if('IntersectionObserver'in window)new IntersectionObserver(es=>{visible=es[0].isIntersecting;schedule()},{threshold:.2}).observe(root);else{visible=true;schedule()}
})();

/* A light, momentum-like local-control sculpture. */
(() => {
 const root=document.querySelector('[data-control-experience]');if(!root)return;
 const art=root.querySelector('.control-visual'), buttons=[...root.querySelectorAll('[data-control-select]')], reduce=matchMedia('(prefers-reduced-motion: reduce)');
 const symbols=['▤','◈','≋','↓'],labels=['On-device media','Workspace access','Channel controls','Windows evaluation'];
 function select(i){buttons.forEach((b,j)=>b.setAttribute('aria-pressed',String(i===j)));art.querySelector('[data-control-icon]').textContent=symbols[i];art.querySelector('[data-control-label]').textContent=labels[i];art.classList.remove('control-shift');void art.offsetWidth;art.classList.add('control-shift')}
 buttons.forEach((b,i)=>{b.hidden=false;b.previousElementSibling.hidden=true;b.addEventListener('pointerenter',e=>{if(e.pointerType==='mouse')select(i)});b.addEventListener('focus',()=>select(i));b.addEventListener('click',()=>select(i))});select(0);
 art.addEventListener('pointermove',e=>{if(reduce.matches||e.pointerType==='touch')return;const b=art.getBoundingClientRect();art.style.setProperty('--tilt-x',((e.clientX-b.left)/b.width-.5)*24+'deg');art.style.setProperty('--tilt-y',((e.clientY-b.top)/b.height-.5)*-20+'deg')},{passive:true});
 art.addEventListener('pointerleave',()=>{art.style.setProperty('--tilt-x','0deg');art.style.setProperty('--tilt-y','0deg')});
})();

/* Reversible liquid lens: an organic aperture over the actual release details.
   The return control closes the same mask; no content or links are duplicated. */
(() => {
 const root=document.querySelector('[data-liquid-release]');if(!root)return;
 const cover=root.querySelector('.liquid-cover'),back=root.querySelector('.liquid-back'),trace=root.querySelector('.liquid-trace'),ret=root.querySelector('.liquid-return'),reduce=matchMedia('(prefers-reduced-motion: reduce)');
 if(!ret||reduce.matches||!CSS.supports('clip-path','polygon(evenodd, 0 0, 100% 0, 100% 100%, 0 100%, 0 0, 40% 40%, 60% 40%, 60% 60%, 40% 60%, 40% 40%)'))return;
 let w=0,h=0,x=0,y=0,tx=0,ty=0,r=0,targetR=0,frame=0,phase=0,last=0,vx=0,vy=0,state='covered',timer=0,restoreFocus=false;
 const clamp=(n,a,b)=>Math.min(b,Math.max(a,n));
 const restingR=()=>Math.min(135,w*.22);
 function measure(){const b=root.getBoundingClientRect();w=b.width;h=b.height;if(!x){x=tx=w*.69;y=ty=h*.48;r=targetR=restingR()}if(state==='opening')targetR=Math.hypot(w,h)*1.8}
 function shape(){
   const speed=Math.min(1,Math.hypot(vx,vy)/70),angle=Math.atan2(vy,vx),pts=[];
   for(let i=0;i<=64;i++){const a=i/64*Math.PI*2;const organic=1+.075*Math.sin(a*3+phase*1.7)+.047*Math.cos(a*5-phase)+.10*speed*Math.cos(a-angle);const xx=x+Math.cos(a)*r*organic+Math.cos(angle)*speed*r*.23*Math.cos(a-angle)**2;const yy=y+Math.sin(a)*r*organic+Math.sin(angle)*speed*r*.23*Math.cos(a-angle)**2;pts.push(xx.toFixed(1)+'px '+yy.toFixed(1)+'px')}
   cover.style.clipPath='polygon(evenodd,0px 0px,'+w+'px 0px,'+w+'px '+h+'px,0px '+h+'px,0px 0px,'+pts.join(',')+','+pts[0]+',0px 0px)';
   trace.style.transform='translate('+x+'px,'+y+'px) translate(-50%,-50%)';trace.style.width=(r*2)+'px';trace.style.height=(r*2)+'px';
 }
 function paint(t){
   frame=0;if(state==='open')return;const f=clamp((t-last||16)/16,.45,2);last=t;
   const dx=tx-x,dy=ty-y;
   vx+=(dx-vx)*.15;vy+=(dy-vy)*.15;x+=dx*.17*f;y+=dy*.17*f;r+=(targetR-r)*(state==='opening'?.12:state==='closing'?.10:.13)*f;phase+=.022*f;shape();
   if(state==='opening'&&r>=targetR*.84){finishOpen();return}
   if(state==='closing'&&Math.abs(r-targetR)<2){finishClose();return}
   if(state==='opening'||state==='closing'||Math.abs(dx)+Math.abs(dy)>1||Math.abs(r-targetR)>1||root.matches(':hover'))frame=requestAnimationFrame(paint);
 }
 function wake(){if(!frame&&state!=='open'){last=performance.now();frame=requestAnimationFrame(paint)}}
 function cancel(){clearTimeout(timer);if(frame)cancelAnimationFrame(frame);frame=0}
 function finishOpen(){
   const focused=document.activeElement===cover;cancel();state='open';root.classList.remove('liquid-opening','liquid-closing');root.classList.add('liquid-open');cover.hidden=true;trace.hidden=true;ret.hidden=reduce.matches;back.inert=false;back.removeAttribute('aria-hidden');
   if(focused){const next=back.querySelector('a');if(next)next.focus({preventScroll:true})}
 }
 function finishClose(){
   cancel();state='covered';root.classList.remove('liquid-closing','liquid-opening','liquid-open');cover.setAttribute('aria-expanded','false');r=targetR=restingR();shape();if(restoreFocus)cover.focus({preventScroll:true});restoreFocus=false;wake();
 }
 function reveal(){
   if(state!=='covered')return;
   state='opening';cover.setAttribute('aria-expanded','true');root.classList.add('liquid-opening');targetR=Math.hypot(w,h)*1.8;wake();timer=setTimeout(()=>{if(state==='opening')finishOpen()},1600)
 }
 function close(){
   if(state!=='open'||reduce.matches)return;
   restoreFocus=document.activeElement===ret;state='closing';measure();x=tx=w*.69;y=ty=h*.48;vx=vy=0;r=Math.hypot(w,h)*1.8;targetR=restingR();root.classList.remove('liquid-open');root.classList.add('liquid-closing');ret.hidden=true;cover.hidden=false;trace.hidden=false;back.inert=true;back.setAttribute('aria-hidden','true');shape();wake();timer=setTimeout(()=>{if(state==='closing')finishClose()},1800)
 }
 root.classList.add('liquid-ready');back.inert=true;back.setAttribute('aria-hidden','true');cover.hidden=false;measure();shape();wake();
 root.addEventListener('pointermove',e=>{if(state!=='covered'||e.pointerType==='touch')return;const b=root.getBoundingClientRect();tx=e.clientX-b.left;ty=e.clientY-b.top;targetR=clamp(w*.18,100,205);wake()},{passive:true});
 root.addEventListener('pointerleave',()=>{if(state==='covered'){tx=w*.69;ty=h*.48;targetR=restingR();wake()}});
 root.addEventListener('click',e=>{if(state==='covered'){e.preventDefault();reveal()}});cover.addEventListener('click',reveal);
 cover.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();reveal()}});
 ret.addEventListener('click',e=>{e.stopPropagation();close()});
 window.addEventListener('resize',()=>{if(state!=='open'){measure();tx=clamp(tx,0,w);ty=clamp(ty,0,h);wake()}},{passive:true});
 reduce.addEventListener('change',()=>{if(reduce.matches)finishOpen();else if(state==='open')ret.hidden=false});
})();

/* Support: mouse hover or keyboard focus reveals a topic; touch displays all
   topics in reading order so no interaction is required. */
(() => {
 const root=document.querySelector('[data-support-lens]');if(!root)return;
 const nav=root.querySelector('.lens-nav'),items=[...root.querySelectorAll('.support-topic')],buttons=[...root.querySelectorAll('[data-lens-select]')],fine=matchMedia('(hover:hover) and (pointer:fine)');let current=-1;
 function choose(i){if(i===current)return;current=i;items.forEach((e,j)=>{e.hidden=i!==j;e.classList.remove('lens-change');if(i===j){void e.offsetWidth;e.classList.add('lens-change')}});buttons.forEach((b,j)=>b.setAttribute('aria-pressed',String(i===j)))}
 function mode(){current=-1;nav.hidden=!fine.matches;root.classList.toggle('lens-ready',fine.matches);if(fine.matches)choose(0);else items.forEach(e=>{e.hidden=false;e.classList.remove('lens-change')})}
 buttons.forEach((b,i)=>{b.addEventListener('pointerenter',e=>{if(fine.matches&&e.pointerType==='mouse')choose(i)});b.addEventListener('focus',()=>{if(fine.matches)choose(i)})});
 nav.addEventListener('keydown',e=>{let i=buttons.indexOf(document.activeElement);if(i<0)return;if(e.key==='Tab'&&!e.shiftKey&&current===i){const link=items[i].querySelector('a');if(link){e.preventDefault();link.focus()}return}if(!['ArrowUp','ArrowDown','Home','End'].includes(e.key))return;e.preventDefault();i=e.key==='Home'?0:e.key==='End'?buttons.length-1:(i+(e.key==='ArrowDown'?1:-1)+buttons.length)%buttons.length;buttons[i].focus()});
 fine.addEventListener('change',mode);mode();
})();

/* Live, readable kinetic type. Preserve semantic HTML, whitespace and emphasis;
   only animate entering content, with no hidden no-script state. */
(() => {
 if(!('IntersectionObserver' in window))return;
 const reduce=matchMedia('(prefers-reduced-motion: reduce)');if(reduce.matches)return;
 const headlines=[...document.querySelectorAll('main h1,main h2:not([data-kinetic-heading]),main h3')].filter(e=>!e.closest('details')&&!e.closest('.reel-caption,.flow-panel,.support-topic,.liquid-back'));
 const texts=[...document.querySelectorAll('main p,main li,footer a')].filter(e=>!e.closest('details,.reel-scene,.control-list,.support-topic,.flow-panel,.liquid-back')&&!e.querySelector('button')&&e.textContent.trim().length>0);
 headlines.forEach(el=>{
   if(el.querySelector('a,button'))return;
   const walker=document.createTreeWalker(el,NodeFilter.SHOW_TEXT),nodes=[];while(walker.nextNode())nodes.push(walker.currentNode);
   let i=0;
   nodes.forEach(n=>{if(!n.textContent.trim())return;const f=document.createDocumentFragment();n.textContent.split(/(\s+)/).forEach(t=>{if(!t)return;if(/^\s+$/.test(t))f.append(t);else{const span=document.createElement('span');span.className='live-type-word';span.style.setProperty('--type-i',i++);span.textContent=t;f.append(span)}});n.replaceWith(f)});
   el.classList.add('live-type');
 });
 const obs=new IntersectionObserver(entries=>entries.forEach(({target, isIntersecting})=>{
   if(!isIntersecting)return;
   if(target.classList.contains('live-type')){target.classList.add('type-in');}
   else{target.classList.add('copy-pop');}
   obs.unobserve(target);
 }),{threshold:0.08});
 headlines.forEach(e=>obs.observe(e));texts.forEach(e=>obs.observe(e));
 reduce.addEventListener('change',()=>{if(reduce.matches)obs.disconnect()});
})();

/* Magnetic typography: pull the headline toward the pointer without changing
   the layout or overwriting its existing entrance transform. */
(() => {
 const fine=matchMedia('(hover:hover) and (pointer:fine)'),reduce=matchMedia('(prefers-reduced-motion: reduce)');
 const heads=[...document.querySelectorAll('main h1, main h2, main h3, #release-panel h2, .liquid-cover-title')].filter(e=>!e.closest('details')&&!e.querySelector('a,button'));
 const clamp=(x,m)=>Math.max(-m,Math.min(m,x));
 heads.forEach(h=>{
   h.classList.add('magnetic-title');let b=null;
   const reset=()=>{h.style.setProperty('--pull-x','0px');h.style.setProperty('--pull-y','0px');h.classList.remove('magnet-active');h.querySelectorAll('.live-type-word,.kinetic-word').forEach(w=>{w.style.removeProperty('--word-pull-x');w.style.removeProperty('--word-pull-y')});b=null};
   h.addEventListener('pointerenter',e=>{if(!fine.matches||reduce.matches||e.pointerType==='touch')return;b=h.getBoundingClientRect();h.classList.add('magnet-active')});
   h.addEventListener('pointermove',e=>{
     if(!fine.matches||reduce.matches||e.pointerType==='touch')return;
     if(!b)b=h.getBoundingClientRect();
     const x=e.clientX-(b.left+b.width/2),y=e.clientY-(b.top+b.height/2);
     h.style.setProperty('--pull-x',clamp(x*.042,18).toFixed(2)+'px');h.style.setProperty('--pull-y',clamp(y*.135,12).toFixed(2)+'px');
     h.classList.add('magnet-active');
     h.querySelectorAll('.live-type-word,.kinetic-word').forEach(w=>{const r=w.getBoundingClientRect(),dx=e.clientX-(r.left+r.width/2),dy=e.clientY-(r.top+r.height/2),weight=Math.max(0,1-Math.hypot(dx,dy)/260);w.style.setProperty('--word-pull-x',clamp(dx*.09*weight,8).toFixed(2)+'px');w.style.setProperty('--word-pull-y',clamp(dy*.12*weight,7).toFixed(2)+'px')})
   },{passive:true});
   h.addEventListener('pointerleave',reset);h.addEventListener('pointercancel',reset);reduce.addEventListener('change',reset);fine.addEventListener('change',reset)
 })
})();

/* Optical edit: the real scroll position drives a small perspective change,
   the crop guides and the opening of the vertical image. */
(() => {
 const scene=document.querySelector('[data-cinema-crop]');if(!scene)return;
 const reduce=matchMedia('(prefers-reduced-motion: reduce)');if(reduce.matches)return;
 const clamp=(v,l,h)=>Math.max(l,Math.min(h,v));let raf=0;
 function render(){raf=0;const b=scene.getBoundingClientRect(),v=innerHeight;if(b.bottom<0||b.top>v)return;const p=clamp((v-b.top)/(v*.82+b.height*.17),0,1),e=p*p*(3-2*p);scene.style.setProperty('--crop-progress',e.toFixed(3));scene.style.setProperty('--source-depth',((1-e)*-9).toFixed(2)+'deg');scene.style.setProperty('--clip-depth',((1-e)*14).toFixed(2)+'deg');scene.style.setProperty('--crop-edge',((1-e)*18).toFixed(2)+'%');scene.style.setProperty('--crop-scale',(1+e*.035).toFixed(3))}
 function update(){if(!raf&&!reduce.matches)raf=requestAnimationFrame(render)}
 scene.classList.add('crop-ready');update();window.addEventListener('scroll',update,{passive:true});window.addEventListener('resize',update,{passive:true});
 reduce.addEventListener('change',()=>{scene.classList.toggle('crop-ready',!reduce.matches);if(!reduce.matches)update()});
})();

/* Fine film-grain fragments follow the editing reel's genuine scene changes.
   A short, bounded burst only: no permanent particle engine. */
(() => {
 const el=document.querySelector('.reel-stage'),canvas=el?.querySelector('.reel-particles');if(!canvas)return;
 const ctx=canvas.getContext('2d'),reduce=matchMedia('(prefers-reduced-motion: reduce)');if(!ctx||reduce.matches)return;
 let w=0,h=0,frame=0,particles=[],last=-1,visible=false;
 const colors=['#bc6d47','#d78a58','#294634','#fff8e7','#a59b83'];
 function size(){const b=el.getBoundingClientRect(),d=Math.min(2,devicePixelRatio||1);w=b.width;h=b.height;canvas.width=Math.max(1,Math.round(w*d));canvas.height=Math.max(1,Math.round(h*d));ctx.setTransform(d,0,0,d,0,0)}
 function stop(){if(frame)cancelAnimationFrame(frame);frame=0;particles=[];ctx.clearRect(0,0,w,h);canvas.hidden=true}
 function tick(t){frame=0;if(!visible||reduce.matches||document.hidden){stop();return}ctx.clearRect(0,0,w,h);particles=particles.filter(a=>t-a.born<a.life);for(const a of particles){const p=(t-a.born)/a.life,fade=Math.sin(Math.PI*p);const x=a.x+a.vx*p,y=a.y+a.vy*p+25*p*p;ctx.save();ctx.translate(x,y);ctx.rotate(a.spin*p);ctx.globalAlpha=fade*a.alpha;ctx.fillStyle=a.color;ctx.fillRect(-a.s/2,-a.s/2,a.s,a.s*.65);ctx.restore()}if(particles.length)frame=requestAnimationFrame(tick);else stop()}
 function burst(){if(reduce.matches||!visible||document.hidden)return;stop();size();canvas.hidden=false;const now=performance.now();for(let i=0;i<75;i++){const side=i%2?1:-1;particles.push({born:now,life:420+Math.random()*520,x:w*(.5+side*.29)+Math.random()*18,y:Math.random()*Math.min(h*.64,280)+20,vx:side*(25+Math.random()*70),vy:(Math.random()-.5)*75,spin:(Math.random()-.5)*5,s:1.5+Math.random()*5,alpha:.3+Math.random()*.52,color:colors[i%colors.length]})}frame=requestAnimationFrame(tick)}
 if('IntersectionObserver'in window)new IntersectionObserver(es=>{visible=es[0].isIntersecting;if(!visible)stop()},{threshold:.18}).observe(el);else visible=true;
 const scenes=[...el.querySelectorAll('[data-cut-scene]')];
 const obs=new MutationObserver(()=>{const i=scenes.findIndex(e=>e.classList.contains('is-current'));if(i>=0&&i!==last){if(last!==-1)burst();last=i}});
 obs.observe(el,{subtree:true,attributes:true,attributeFilter:['class']});last=scenes.findIndex(e=>e.classList.contains('is-current'));
 reduce.addEventListener('change',()=>{if(reduce.matches)stop()});document.addEventListener('visibilitychange',()=>{if(document.hidden)stop()})
})();

/* A final film-tunnel shot inspired by perspective flythroughs and warp
   transitions. Scroll and pointer displacement drive the camera; it rests
   when the visitor rests, and uses no WebGL or third-party code. */
(() => {
 const el=document.querySelector('.final-tunnel'),canvas=el?.querySelector('.film-tunnel');if(!canvas)return;
 const ctx=canvas.getContext('2d'),reduce=matchMedia('(prefers-reduced-motion: reduce)');if(!ctx||reduce.matches)return;
 let w=0,h=0,raf=0,px=0,py=0,tx=0,ty=0,visible=false;
 const clamp=(v,l,h)=>Math.max(l,Math.min(h,v));
 function size(){const b=el.getBoundingClientRect(),d=Math.min(2,devicePixelRatio||1);w=b.width;h=b.height;canvas.width=Math.max(1,Math.round(w*d));canvas.height=Math.max(1,Math.round(h*d));ctx.setTransform(d,0,0,d,0,0);wake()}
 function render(){
  raf=0;if(!visible||reduce.matches||document.hidden)return;
  const b=el.getBoundingClientRect(),p=clamp((innerHeight-b.top)/(innerHeight+h),0,1);px+=(tx-px)*.16;py+=(ty-py)*.16;ctx.clearRect(0,0,w,h);
  const cx=w*(.52+px*.09),cy=h*(.48+py*.12),phase=p*4.5;
  for(let i=15;i>=0;i--){const z=((i+phase)%16+1)/16,scale=.035+Math.pow(z,2.7)*1.18,ww=w*scale,hh=h*scale*1.18,x=cx-ww/2+(z-.3)*w*.075,y=cy-hh/2;ctx.save();ctx.translate(x+ww/2,y+hh/2);ctx.rotate((z-.45)*.12+px*.05);ctx.globalAlpha=.19+z*.32;ctx.lineWidth=Math.max(.55,z*1.5);ctx.strokeStyle=i%4===0?'#bc6d47':'#294634';ctx.strokeRect(-ww/2,-hh/2,ww,hh);ctx.globalAlpha=.12+z*.23;const holes=12,step=ww/holes,hw=Math.max(.6,step*.34),ht=Math.max(.7,hh*.042);ctx.fillStyle='#294634';for(let j=0;j<holes;j++){const xx=-ww/2+step*(j+.33);ctx.fillRect(xx,-hh/2+ht*1.2,hw,ht);ctx.fillRect(xx,hh/2-ht*2.2,hw,ht)}ctx.restore()}
  ctx.save();ctx.strokeStyle='#bc6d47';ctx.globalAlpha=.44;ctx.beginPath();ctx.moveTo(cx-13,cy);ctx.lineTo(cx+13,cy);ctx.moveTo(cx,cy-8);ctx.lineTo(cx,cy+8);ctx.stroke();ctx.restore();
  if(Math.abs(tx-px)+Math.abs(ty-py)>.015)wake()
 }
 function wake(){if(visible&&!raf&&!reduce.matches)raf=requestAnimationFrame(render)}
 canvas.hidden=false;el.classList.add('tunnel-ready');
 if('IntersectionObserver'in window)new IntersectionObserver(es=>{visible=es[0].isIntersecting;if(visible){size();wake()}},{threshold:0}).observe(el);else{visible=true;size()}
 window.addEventListener('scroll',wake,{passive:true});window.addEventListener('resize',size,{passive:true});
 el.addEventListener('pointermove',e=>{if(e.pointerType==='touch')return;const b=el.getBoundingClientRect();tx=clamp((e.clientX-b.left)/b.width*2-1,-1,1);ty=clamp((e.clientY-b.top)/b.height*2-1,-1,1);wake()},{passive:true});
 el.addEventListener('pointerleave',()=>{tx=ty=0;wake()});
 reduce.addEventListener('change',()=>{if(!reduce.matches)wake()});document.addEventListener('visibilitychange',wake)
})();
