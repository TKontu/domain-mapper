(function(){
var root=document.documentElement;
try{var t=localStorage.getItem('rs-theme');if(t)root.dataset.theme=t;
else if(window.matchMedia&&matchMedia('(prefers-color-scheme: dark)').matches)root.dataset.theme='dark';}catch(e){}
function $(s,el){return (el||document).querySelector(s);}
function $$(s,el){return Array.prototype.slice.call((el||document).querySelectorAll(s));}
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){
  return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
var WORDS={offers:'Offers / listed',inferred:'Inferred',not_stated:'Not stated',na:'n/a',unverified:'Unverified'};
/*op[*/WORDS.operator='Operator statement';WORDS.not_offered='Not offered (operator)';/*]op*/
var D=null;var el=document.getElementById('cap-data');if(el){D=JSON.parse(el.textContent);}
window.rsTheme=function(){var d=root.dataset.theme==='dark'?'light':'dark';root.dataset.theme=d;
  try{localStorage.setItem('rs-theme',d);}catch(e){}};
var tip=document.createElement('div');tip.className='tip';document.body.appendChild(tip);
var drawer=document.createElement('aside');drawer.className='drawer';drawer.setAttribute('aria-live','polite');
document.body.appendChild(drawer);
function closeDrawer(){drawer.classList.remove('open');}
document.addEventListener('keydown',function(e){if(e.key==='Escape')closeDrawer();});
function host(u){var m=/^https?:\/\/([^\/]+)/.exec(u||'');return m?m[1]:'';}
function link(u){if(!/^https?:\/\//i.test(String(u||'')))return esc(u||'');return '<a href="'+esc(u)+'" target="_blank" rel="noopener">'+esc(u)+'</a>';}
function marked(q,claim){var s=esc(q);if(!claim)return '<mark>'+s+'</mark>';
  var words=String(claim).toLowerCase().match(/[a-z\u00c0-\u024f0-9]{5,}/g)||[];
  words.forEach(function(w){s=s.replace(new RegExp('('+w.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')+')','ig'),'<mark>$1</mark>');});
  return s;}
function cellOf(k){return D&&D.cells[k]?D.cells[k]:null;}
function colOf(k){return D.cols[+k.split(':')[1]];}
function provOf(k){var id=k.split(':')[0];for(var i=0;i<D.providers.length;i++)if(String(D.providers[i].id)===id)return D.providers[i];return null;}
function row(dt,dd){return dd?'<dt>'+esc(dt)+'</dt><dd>'+dd+'</dd>':'';}
function openKey(k){
  var c=cellOf(k)||{s:'not_stated'},col=colOf(k),p=provOf(k),d=c.d||{};
  var h='<button class="x" onclick="this.parentNode.classList.remove(\'open\')" aria-label="close">\u2715</button>';
  h+='<h3>'+esc(col.label)+'</h3><p><span class="chip"><span class="sq st-'+esc(c.s)+'"></span>'+esc(WORDS[c.s]||c.s)+'</span> '
    +(p?(p.page?'<a href="'+esc(p.page)+'">'+esc(p.name)+'</a>':esc(p.name)):'')+'</p><dl>';
  h+=row('Value',esc(c.v||''));h+=row('Topic',esc(col.row_label));h+=row('Statement',esc(d.statement||''));
  h+=row('Basis',esc(d.basis||''));h+=row('Rule',esc(d.rule||''));
  h+=row('Model',esc([d.model,d.version].filter(Boolean).join(' \u00b7 ')));
  h+=row('Judge',esc([d.judge_model,d.verdict].filter(Boolean).join(': '))+(d.judge_reason?'<br><small>'+esc(d.judge_reason)+'</small>':''));
  h+=row('Support',esc(d.support||''));h+=row('Run id',esc(d.run_id||''));h+=row('Item',esc(d.item||''));
  h+=row('Checked',esc(d.check_date||''));h+=row('Register sha',esc(d.register_sha256||''));
  h+='</dl>';
  (d.matches||[]).forEach(function(m){h+='<blockquote><b>'+esc(m.register)+'</b> '+esc(m.register_id||'')+' '+esc(m.status||'')
    +'<br>'+esc(m.scope||'')+'<br>'+link(m.source_url)+'</blockquote>';});
/*op[*/  if(d.operator){h+='<h3>Operator statement (not evidence found by a model)</h3>'+(c.n?'<p>'+esc(c.n)+'</p>':'');
    (d.operator.statements||[]).forEach(function(s){h+='<blockquote>\u201c'+esc(s.verbatim)+'\u201d<br><small>'+esc(s.date)
      +(s.detail?' \u00b7 '+esc(s.detail):'')+' \u00b7 receipt '+esc(s.receipt)+', sha256 '+esc(s.sha256)+'</small></blockquote>';});}
/*]op*/
  var qs=d.quotes||[];
  if(qs.length){h+='<h3>Quotes'+(d.shown?': '+esc(d.shown):' ('+qs.length+')')+'</h3>';}
  qs.forEach(function(q){h+='<blockquote>\u201c'+marked(q.quote,d.statement||c.v)+'\u201d<br><small>'+link(q.url)
    +(q.date?' \u00b7 snapshot '+esc(String(q.date).slice(0,10)):'')+(q.tier?' \u00b7 '+esc(q.tier):'')+'</small></blockquote>';});
  if(!qs.length&&!(d.matches||[]).length){h+='<p class="lede">'+esc(d.why||c.t||'No source supports a value here.')+'</p>';}
  if(d.criterion&&p){h+='<form class="flag" method="post" action="'+esc(D.flag)+'"><input type="hidden" name="entity" value="'+esc(p.id)
    +'"><input type="hidden" name="criterion" value="'+esc(d.criterion)+'"><input name="reason" required placeholder="what is wrong?"><button>flag</button></form>';}
  else{h+='<p class="lede"><small>Flagging applies to rubric criteria; flag this provider on its entity page.</small></p>';}
  drawer.innerHTML=h;drawer.classList.add('open');}
window.rsOpen=openKey;
document.addEventListener('mouseover',function(e){var t=e.target.closest&&e.target.closest('[data-k]');
  if(!t||!D){tip.style.display='none';return;}
  var k=t.getAttribute('data-k'),c=cellOf(k)||{s:'not_stated'},col=colOf(k),d=c.d||{},q=(d.quotes||[])[0];
  tip.innerHTML='<b>'+esc(col.label)+'</b>'+esc(WORDS[c.s])+(c.v?': '+esc(c.v):'')/*op[*/+(c.n?' \u00b7 '+esc(c.n):'')/*]op*/+(d.statements?' \u00b7 '+esc(d.statements):'')
    +(q?'<q>\u201c'+esc(String(q.quote).slice(0,160))+'\u201d</q><small>'+esc(host(q.url))+'</small>':'');
  tip.style.display='block';});
document.addEventListener('mousemove',function(e){if(tip.style.display==='block'){
  tip.style.left=Math.min(e.clientX+14,innerWidth-360)+'px';tip.style.top=(e.clientY+14)+'px';}});
document.addEventListener('click',function(e){
  var t=e.target.closest&&e.target.closest('[data-k]');
  if(t&&D){e.preventDefault();openKey(t.getAttribute('data-k'));return;}
  var c=e.target.closest&&e.target.closest('td.cell');
  if(c&&!e.target.closest('form')&&!e.target.closest('a')){var pop=c.querySelector('.pop');
    if(pop){e.preventDefault();var f=c.querySelector('form.flag');
      drawer.innerHTML='<button class="x" onclick="this.parentNode.classList.remove(\'open\')">\u2715</button>'
        +(c.querySelector('summary')?'<h3>'+c.querySelector('summary').innerHTML+'</h3>':'')+pop.innerHTML+(f?f.outerHTML:'');
      drawer.classList.add('open');}}});
var hl={kind:null,val:null};
function applyHl(){var on=!!hl.kind;document.body.classList.toggle('hl',on);
  $$('[data-k]').forEach(function(s){var lit=on&&s.getAttribute(hl.kind==='state'?'data-s':'data-r')===hl.val;s.classList.toggle('lit',lit);});
  $$('.legend button,.topics button').forEach(function(b){b.classList.toggle('on',on&&b.dataset.kind===hl.kind&&b.dataset.val===hl.val);});}
$$('.legend button,.topics button').forEach(function(b){b.addEventListener('click',function(){
  if(hl.kind===b.dataset.kind&&hl.val===b.dataset.val){hl={kind:null,val:null};}else{hl={kind:b.dataset.kind,val:b.dataset.val};}
  applyHl();});});
var q=$('#rs-q');
function filterAll(){var term=(q&&q.value||'').toLowerCase().trim();var f=$('#rs-filter'),fv=f?f.value:'';
  $$('[data-search]').forEach(function(x){var ok=!term||x.getAttribute('data-search').toLowerCase().indexOf(term)>=0;
    if(ok&&fv){var parts=fv.split('=');var v=JSON.parse(x.getAttribute('data-'+parts[0])||'[]');ok=v.indexOf(parts.slice(1).join('='))>=0;}
    x.style.display=ok?'':'none';});
  $$('.group').forEach(function(g){var n=$$('.card',g).filter(function(c){return c.style.display!=='none';}).length;
    g.style.display=n?'':'none';var s=$('.group-h .n',g);if(s)s.textContent=n;});
  if(window.capFilter)window.capFilter();}
if(q){var m=/[?&]q=([^&]*)/.exec(location.search);if(m)q.value=decodeURIComponent(m[1].replace(/\+/g,' '));
  q.addEventListener('input',filterAll);
  q.addEventListener('keydown',function(e){if(e.key==='Enter'&&!$('[data-search]')){location.href=q.dataset.home+'?q='+encodeURIComponent(q.value);}});}
var f=$('#rs-filter');if(f)f.addEventListener('change',filterAll);
var so=$('#rs-sort');function sortCards(){if(!so)return;$$('.cards').forEach(function(box){
  var cs=$$('.card',box);cs.sort(function(a,b){if(so.value==='filled'){var d=(+b.dataset.filled)-(+a.dataset.filled);if(d)return d;}
    return a.dataset.name.localeCompare(b.dataset.name);});cs.forEach(function(c){box.appendChild(c);});});}
if(so)so.addEventListener('change',sortCards);
var gb=$('#rs-group');if(gb)gb.addEventListener('change',function(){$$('.grouping').forEach(function(x){x.hidden=x.dataset.by!==gb.value;});
  filterAll();});
var cmp=$('#rs-compare');
function drawCompare(){if(!cmp||!D)return;var ids=$$('select.pick').map(function(s){return s.value;}).filter(Boolean);
  var h='<table class="mx"><thead><tr><th>Topic</th><th>Column</th>';
  ids.forEach(function(id){var p=D.providers.filter(function(x){return String(x.id)===id;})[0];
    h+='<th>'+(p.page?'<a href="'+esc(p.page)+'">'+esc(p.name)+'</a>':esc(p.name))+'</th>';});
  h+='</tr></thead><tbody>';var only=$('#rs-diff')&&$('#rs-diff').checked;
  var last='';D.order.forEach(function(i){var col=D.cols[i];var ss=ids.map(function(id){var c=D.cells[id+':'+i];return c?c.s:'not_stated';});
    if(only&&ss.every(function(s){return s===ss[0];}))return;
    h+='<tr><th>'+(col.row_label!==last?esc(col.row_label):'')+'</th><th>'+esc(col.label)+'</th>';last=col.row_label;
    ids.forEach(function(id,j){var c=D.cells[id+':'+i];h+='<td class="k" data-k="'+esc(id+':'+i)+'" data-s="'+ss[j]+'" data-r="'+esc(col.row)+'"><span class="sq st-'+ss[j]+'"></span><span class="v">'+esc(c?c.v:'')/*op[*/+(c&&c.n?' \u00b7 '+esc(c.n):'')/*]op*/+'</span></td>';});
    h+='</tr>';});
  cmp.innerHTML=h+'</tbody></table>';}
$$('select.pick').forEach(function(s){s.addEventListener('change',drawCompare);});
var df=$('#rs-diff');if(df)df.addEventListener('change',drawCompare);
drawCompare();filterAll();
})();
