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
  reduce.addEventListener('change', () => { schedule(); glow.classList.remove('is-active'); });
  window.addEventListener('pointermove', event => {
    if (reduce.matches || !finePointer.matches || document.querySelector('dialog[open]')) {
      glow.classList.remove('is-active'); return;
    }
    glow.style.setProperty('--glow-x', event.clientX + 'px');
    glow.style.setProperty('--glow-y', event.clientY + 'px');
    glow.classList.add('is-active');
  }, {passive:true});
  document.documentElement.addEventListener('pointerleave', () => glow.classList.remove('is-active'));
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
