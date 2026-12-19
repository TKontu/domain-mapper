(function(){
var root=document.documentElement;
try{var t=localStorage.getItem('rs-theme');if(t)root.dataset.theme=t;
else if(window.matchMedia&&matchMedia('(prefers-color-scheme: dark)').matches)root.dataset.theme='dark';}catch(e){}
function $(s,el){return (el||document).querySelector(s);}
function $$(s,el){return Array.prototype.slice.call((el||document).querySelectorAll(s));}
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){
  return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
var WORDS=__KIND_WORDS__;
/*op[*/(function(w){for(var k in w)WORDS[k]=w[k];})(__OPERATOR_KINDS__);/*]op*/
/*cp[*/(function(w){for(var k in w)WORDS[k]=w[k];})(__CONDITION_KINDS__);
// the conditions of the rule that a quote proves, each with the words that prove it
function proof(q){var p=q.proof;if(!p)return '';
  return '<div class="cond"><b>'+esc(p.head)+'</b>'+(p.met||[]).map(function(m){
    return '<div>'+esc(m.n)+'. '+esc(m.text)+' <q>'+esc(m.words)+'</q></div>';}).join('')+'</div>';}/*]cp*/
var D=null;var el=document.getElementById('cap-data');if(el){D=JSON.parse(el.textContent);}
window.rsTheme=function(){var d=root.dataset.theme==='dark'?'light':'dark';root.dataset.theme=d;
  try{localStorage.setItem('rs-theme',d);}catch(e){}};
var tip=document.createElement('div');tip.className='tip';document.body.appendChild(tip);
var drawer=document.createElement('aside');drawer.className='drawer';drawer.setAttribute('aria-live','polite');
document.body.appendChild(drawer);
var opener=null;
function closeDrawer(){drawer.classList.remove('open');if(opener&&opener.focus)opener.focus();opener=null;}
drawer.addEventListener&&drawer.addEventListener('click',function(e){if(e.target.closest('.x'))closeDrawer();});
document.addEventListener('keydown',function(e){if(e.key==='Escape')closeDrawer();});
function host(u){var m=/^https?:\/\/([^\/]+)/.exec(u||'');return m?m[1]:'';}
function link(u){if(!/^https?:\/\//i.test(String(u||'')))return esc(u||'');return '<a href="'+esc(u)+'" target="_blank" rel="noopener">'+esc(u)+'</a>';}
function marked(q,claim){var s=esc(q);if(!claim)return '<mark>'+s+'</mark>';
  var words=String(claim).toLowerCase().match(/[a-z\u00c0-\u024f0-9]{5,}/g)||[];
  words.forEach(function(w){s=s.replace(new RegExp('('+w.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')+')','ig'),'<mark>$1</mark>');});
  return s;}
function cellOf(k){return D&&D.cells[k]?D.cells[k]:null;}
function kindOf(c){return c&&c.c||'blank';}
// the text of a cell in a table and in the tip
function shown(c){var v=c&&c.v||'';
/*op[*/  if(c&&(c.c==='operator'||c.c==='not_offered'))v=v.replace(/\s*\(?operator statement \d{4}-\d\d-\d\d\)?$/,'')||'yes';/*]op*/
  return v;}
// the group of a column in words: the family "Other" alone says nothing
function topicOf(col){var names={services:['Services','Other services'],sectors:['Sectors served','Other sectors']}[col.group];
  if(!names||!/^Other( \(sectors\))?$/.test(col.row_label))return col.row_label;
  return names[D.cols.some(function(x){return x.group===col.group&&x.row_label!==col.row_label;})?1:0];}
function colOf(k){return D.cols[+k.split(':')[1]];}
function provOf(k){var id=k.split(':')[0];for(var i=0;i<D.providers.length;i++)if(String(D.providers[i].id)===id)return D.providers[i];return null;}
function row(dt,dd){return dd?'<dt>'+esc(dt)+'</dt><dd>'+dd+'</dd>':'';}
function openKey(k){
  var c=cellOf(k)||{},col=colOf(k),p=provOf(k),d=c.d||{},kind=kindOf(c);
  tip.style.display='none';
  var h='<button class="x" aria-label="close">\u2715</button>';
  h+='<h3>'+esc(col.label)+'</h3><p><span class="chip"><span class="sq" data-c="'+esc(kind)+'"></span>'+esc(WORDS[kind])+'</span> '
    +(p?(p.page?'<a href="'+esc(p.page)+'">'+esc(p.name)+'</a>':esc(p.name)):'')+'</p><dl>';
  h+=row('Value',esc(c.v||''));h+=row('Topic',esc(topicOf(col)));h+=row('Statement',esc(d.statement||''));
  if(c.pg||d.parent_group)h+=row('Provenance',esc("Evidence from a parent group's pages"));
  if(d.unverified_llm)h+=row('Notice',esc((d.note&&String(d.note).trim())||'Read by an LLM; not through the answer check'));
  var o=(d.origin&&typeof d.origin==='object'&&!Array.isArray(d.origin))?d.origin:{};
  h+=row('Basis',esc(d.basis||''));h+=row('Rule',esc(d.rule||''));
  h+=row('Model',esc([d.model||o.model,d.version||o.rubric_version].filter(Boolean).join(' \u00b7 ')));
  h+=row('Judge',esc([d.judge_model||d.support_judge,d.verdict].filter(Boolean).join(': '))+(d.judge_reason?'<br><small>'+esc(d.judge_reason)+'</small>':''));
  h+=row('Support',esc(d.support||''));h+=row('Run id',esc(d.run_id||o.run_id||''));h+=row('Item',esc(d.item||''));
  h+=row('Checked',esc(d.check_date||(o.assessed_at?String(o.assessed_at).slice(0,10):'')));h+=row('Register sha',esc(d.register_sha256||''));
  h+=row('Unit rule',esc(d.unit_reason||''));
/*cp[*/  h+=row('Conditions',esc(d.conditions&&d.conditions.note||''));/*]cp*/
  h+='</dl>';
  (d.matches||[]).forEach(function(m){h+='<blockquote><b>'+esc(m.register)+'</b> '+esc(m.register_id||'')+' '+esc(m.status||'')
    +'<br>'+esc(m.scope||'')+'<br>'+link(m.source_url)+'</blockquote>';});
/*op[*/  if(d.operator){h+='<h3>Operator statement (not evidence found by a model)</h3>'+(c.n?'<p>'+esc(c.n)+'</p>':'');
    (d.operator.statements||[]).forEach(function(s){
      var parts=[];
      if(s.date&&String(s.date).trim())parts.push(esc(String(s.date).trim()));
      if(s.detail&&String(s.detail).trim())parts.push(esc(String(s.detail).trim()));
      var rec=[];
      if(s.receipt&&String(s.receipt).trim())rec.push('receipt '+esc(String(s.receipt).trim()));
      if(s.sha256&&String(s.sha256).trim())rec.push('sha256 '+esc(String(s.sha256).trim()));
      if(rec.length)parts.push(rec.join(', '));
      var meta=parts.join(' \u00b7 ');
      h+='<blockquote>\u201c'+esc(s.verbatim)+'\u201d'+(meta?'<br><small>'+meta+'</small>':'')+'</blockquote>';});}
/*]op*/
  var qs=d.quotes||[];
  if(qs.length){h+='<h3>Quotes'+(d.shown?': '+esc(d.shown):' ('+qs.length+')')+'</h3>';}
  qs.forEach(function(q){h+='<blockquote>\u201c'+marked(q.quote,/*cp[*/kind==='some_proven'?'':/*]cp*/d.statement||c.v)+'\u201d<br><small>'+link(q.url)
    +(q.date?' \u00b7 snapshot '+esc(String(q.date).slice(0,10)):'')+(q.tier?' \u00b7 '+esc(q.tier):'')+'</small></blockquote>';/*cp[*/h+=proof(q);/*]cp*/});
  if(!qs.length&&!(d.matches||[]).length){h+='<p class="lede">'+esc(d.why||c.t||'No source supports a value here.')+'</p>';}
  if(d.criterion&&p){h+='<form class="flag" method="post" action="'+esc(D.flag)+'"><input type="hidden" name="entity" value="'+esc(p.id)
    +'"><input type="hidden" name="criterion" value="'+esc(d.criterion)+'"><input name="reason" required placeholder="what is wrong?"><button>flag</button></form>';}
  else{h+='<p class="lede"><small>Flagging applies to rubric criteria; flag this provider on its entity page.</small></p>';}
  drawer.innerHTML=h;drawer.classList.add('open');}
window.rsOpen=openKey;
function showTip(t){if(!t||!D){tip.style.display='none';mark(null);return;}
  var k=t.getAttribute('data-k'),c=cellOf(k)||{},col=colOf(k),p=provOf(k),d=c.d||{},q=(d.quotes||[])[0],kind=kindOf(c),v=shown(c);
  tip.innerHTML='<b>'+esc(col.label)+'</b>'+(p?'<div>'+esc(p.name)+'</div>':'')
    +'<span class="sq" data-c="'+esc(kind)+'"></span> '+esc(WORDS[kind])+(v&&kind!=='not_listed'/*cp[*/&&kind!=='some_proven'/*]cp*/?': '+esc(v):'')
    +(c.s==='inferred'||c.s==='unverified'?' \u00b7 '+c.s:'')+(d.statements?' \u00b7 '+esc(d.statements):'')
    +(q?'<q>\u201c'+esc(String(q.quote).slice(0,160))+'\u201d</q><small>'+esc(host(q.url))+'</small>':'')
    +(!q&&!d.matches/*op[*/&&!d.operator/*]op*/&&d.why?'<small>'+esc(d.why)+'</small>':'')
    +(c.pg||d.parent_group?'<small>'+esc("Evidence from a parent group's pages")+'</small>':'')/*op[*/
    +(d.operator?'<div class="said">'+esc(c.n||'')+(d.operator.statements||[]).map(function(s){
      return '<q>\u201c'+esc(String(s.verbatim).slice(0,240))+'\u201d</q>';}).join('')+'</div>':'')/*]op*/;
  tip.style.display='block';mark(k);}
// the heading of the column that the tip is about
function mark(k){$$('.ov th.at').forEach(function(h){h.classList.remove('at');});
  if(k)$$('.ov th[data-i="'+k.split(':')[1]+'"]').forEach(function(h){h.classList.add('at');});}
function placeTip(x,y){var h=tip.offsetHeight||0;tip.style.left=Math.max(4,Math.min(x+14,innerWidth-360))+'px';
  tip.style.top=(y+14+h>innerHeight?Math.max(4,y-14-h):y+14)+'px';}
$$('[data-k][title]').forEach(function(c){c.removeAttribute('title');});  // the tip shows it
document.addEventListener('mouseover',function(e){showTip(e.target.closest&&e.target.closest('[data-k]'));});
document.addEventListener('mousemove',function(e){if(tip.style.display==='block')placeTip(e.clientX,e.clientY);});
document.addEventListener('focusin',function(e){var t=e.target.closest&&e.target.closest('.ov [data-k]');
  if(!t||!t.matches(':focus-visible'))return;showTip(t);var r=t.getBoundingClientRect();placeTip(r.left,r.bottom-8);});
document.addEventListener('focusout',function(e){if(e.target.closest&&e.target.closest('.ov [data-k]'))showTip(null);});
// one cell of the overview is in the tab order, the arrow keys move on from it
document.addEventListener('keydown',function(e){var t=e.target.closest&&e.target.closest('.ov [data-k]');if(!t)return;
  var row=t.closest('tr'),rows=$$('.ov tr.prov').filter(function(r){return r.style.display!=='none';}),
    cells=$$('[data-k]',row),i=cells.indexOf(t),j=rows.indexOf(row);
  var to={ArrowLeft:[j,i-1],ArrowRight:[j,i+1],ArrowUp:[j-1,i],ArrowDown:[j+1,i],Home:[j,0],End:[j,cells.length-1]}[e.key];
  if(!to)return;e.preventDefault();var next=rows[to[0]]&&$$('[data-k]',rows[to[0]])[to[1]];
  if(next){$$('.ov [data-k][tabindex="0"]').forEach(function(x){x.tabIndex=-1;});next.tabIndex=0;next.focus();}});
document.addEventListener('click',function(e){
  var t=e.target.closest&&e.target.closest('[data-k]');
  if(t&&D){e.preventDefault();openKey(t.getAttribute('data-k'));opener=t;
    var x=$('.x',drawer);if(x)x.focus();return;}
  var c=e.target.closest&&e.target.closest('td.cell');
  if(c&&!e.target.closest('form')&&!e.target.closest('a')){var pop=c.querySelector('.pop');
    if(pop){e.preventDefault();var f=c.querySelector('form.flag');
      drawer.innerHTML='<button class="x">\u2715</button>'
        +(c.querySelector('summary')?'<h3>'+c.querySelector('summary').innerHTML+'</h3>':'')+pop.innerHTML+(f?f.outerHTML:'');
      drawer.classList.add('open');}}});
var hl={kind:null,val:null};
function applyHl(){var on=!!hl.kind;document.body.classList.toggle('hl',on);
  $$('[data-k]').forEach(function(s){var lit=on&&(hl.kind==='state'?s.getAttribute('data-c')||'blank':s.getAttribute('data-r'))===hl.val;s.classList.toggle('lit',lit);});
  $$('button[data-kind]').forEach(function(b){var me=on&&b.dataset.kind===hl.kind&&b.dataset.val===hl.val;
    b.classList.toggle('on',me);b.setAttribute('aria-pressed',me);});}
$$('button[data-kind]').forEach(function(b){b.addEventListener('click',function(){
  if(hl.kind===b.dataset.kind&&hl.val===b.dataset.val){hl={kind:null,val:null};}else{hl={kind:b.dataset.kind,val:b.dataset.val};}
  applyHl();});});
var q=$('#rs-q');
function filterAll(){var term=(q&&q.value||'').toLowerCase().trim();var f=$('#rs-filter'),fv=f?f.value:'';
  var tf=$('#rs-topic-filter'),tv=tf?tf.value:'';
  $$('[data-search]').forEach(function(x){var ok=!term||x.getAttribute('data-search').toLowerCase().indexOf(term)>=0;
    if(ok&&fv){var parts=fv.split('=');var v=JSON.parse(x.getAttribute('data-'+parts[0])||'[]');ok=v.indexOf(parts.slice(1).join('='))>=0;}
    if(ok&&tv){ok=x.getAttribute('data-gate')===tv;}
    x.style.display=ok?'':'none';});
  countGroups();
  if(window.capFilter)window.capFilter();}
if(q){var m=/[?&]q=([^&]*)/.exec(location.search);if(m)q.value=decodeURIComponent(m[1].replace(/\+/g,' '));
  q.addEventListener('input',filterAll);
  q.addEventListener('keydown',function(e){if(e.key==='Enter'&&!$('[data-search]')){location.href=q.dataset.home+'?q='+encodeURIComponent(q.value);}});}
var f=$('#rs-filter');if(f)f.addEventListener('change',filterAll);
var tf=$('#rs-topic-filter');if(tf)tf.addEventListener('change',filterAll);
// the rows of the overview in their order, under a heading with a count for each group
var so=$('#rs-sort'),gb=$('#rs-group'),ov=$('.ov');
function visible(body){return $$('tr.prov',body).filter(function(r){return r.style.display!=='none';}).length;}
function countGroups(){if(!ov)return;$$('tbody',ov).forEach(function(b){var head=$('.gh',b);if(!head)return;var n=visible(b);
    head.style.display=n?'':'none';$('.n',head).textContent=n;});
  var first=$$('tr.prov',ov).filter(function(r){return r.style.display!=='none';})[0];  // keep one cell in the tab order
  var at=$('[data-k][tabindex="0"]',ov);
  if(first&&at&&at.closest('tr').style.display==='none'){at.tabIndex=-1;$('[data-k]',first).tabIndex=0;}}
function arrange(){if(!ov)return;var rows=$$('tr.prov',ov),by=gb?gb.value:'',groups={};
  rows.sort(function(a,b){return (so&&so.value==='filled'?(+b.dataset.filled)-(+a.dataset.filled):0)||a.dataset.name.localeCompare(b.dataset.name);});
  rows.forEach(function(r){var g=by?r.getAttribute('data-by-'+by):'';(groups[g]=groups[g]||[]).push(r);});
  var old=$$('tbody',ov);
  Object.keys(groups).sort(function(a,b){return (a==='not stated')-(b==='not stated')||a.localeCompare(b);}).forEach(function(g){
    var body=document.createElement('tbody');
    if(by)body.innerHTML='<tr class="gh"><th scope="rowgroup" colspan="'+(D.cols.length+1)+'"><span>'+esc(g)+' <span class="n"></span></span></th></tr>';
    groups[g].forEach(function(r){body.appendChild(r);});ov.appendChild(body);});
  old.forEach(function(b){b.remove();});countGroups();}
if(so)so.addEventListener('change',arrange);if(gb)gb.addEventListener('change',arrange);
var cmp=$('#rs-compare');
function drawCompare(){if(!cmp||!D)return;var ids=$$('select.pick').map(function(s){return s.value;}).filter(Boolean);
  var h='<table class="mx"><thead><tr><th scope="col">Topic</th><th scope="col">Column</th>';
  ids.forEach(function(id){var p=D.providers.filter(function(x){return String(x.id)===id;})[0];
    h+='<th scope="col">'+(p.page?'<a href="'+esc(p.page)+'">'+esc(p.name)+'</a>':esc(p.name))+'</th>';});
  h+='</tr></thead><tbody>';var only=$('#rs-diff')&&$('#rs-diff').checked;
  var last='';D.order.forEach(function(i){var col=D.cols[i];var ks=ids.map(function(id){return kindOf(D.cells[id+':'+i]);});
    if(only&&ks.every(function(k){return k===ks[0];}))return;
    var ss=ids.map(function(id){var c=D.cells[id+':'+i];return c?c.s:'not_stated';});
    h+='<tr><td class="g">'+(col.row_label!==last?esc(topicOf(col)):'')+'</td><th scope="row">'+esc(col.label)+'</th>';last=col.row_label;
    ids.forEach(function(id,j){var c=D.cells[id+':'+i];h+='<td class="k" data-k="'+esc(id+':'+i)+'" data-s="'+ss[j]+'" data-r="'+esc(col.row)+'"'
      +(c?' data-c="'+esc(kindOf(c))+'"':'')+'><span class="v">'+esc(shown(c))+'</span>'+(c&&c.pg?'<span class="pg"></span>':'')/*op[*/+(c&&c.d.operator?'<i class="op"></i>':'')/*]op*/+'</td>';});
    h+='</tr>';});
  cmp.innerHTML=h+'</tbody></table>';applyHl();}
$$('select.pick').forEach(function(s){s.addEventListener('change',drawCompare);});
var df=$('#rs-diff');if(df)df.addEventListener('change',drawCompare);
drawCompare();filterAll();
})();
