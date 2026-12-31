/* Shared table controls. Preferences stay in this browser; market data is untouched. */
(function (root) {
  'use strict';
  const prefix = 'nse-table-v1:';
  const clean = value => value == null ? '' : String(value).trim();
  const categoryValue = value => clean(value) || '—';
  function categoryChoices(column, rows=[], getValue=()=>null) {
    return [...new Set([...(column.options||[]),...rows.map(row=>getValue(row,column))].map(categoryValue))]
      .sort((a,b)=>a.localeCompare(b,undefined,{sensitivity:'base',numeric:true}));
  }
  function numeric(value) {
    if (value == null || clean(value) === '' || clean(value) === '—') return null;
    if (typeof value === 'number') return Number.isFinite(value) ? value : null;
    const match = clean(value).replace(/,/g, '').match(/[-+]?\d*\.?\d+/);
    return match && Number.isFinite(Number(match[0])) ? Number(match[0]) : null;
  }
  function selectRows(rows, columns, settings, getValue) {
    const filtered = rows.filter(row => columns.every(column => {
      const filter = settings.filters?.[column.key];
      if (!filter) return true;
      const value = column.filterValue ? column.filterValue(row) : getValue(row, column);
      if (column.type === 'category') {
        return !filter.values?.length || filter.values.includes(categoryValue(value));
      }
      if (column.type === 'number') {
        const n = numeric(value), threshold = numeric(filter.value);
        return threshold == null || n != null && (filter.op === 'lt' ? n < threshold : n > threshold);
      }
      return clean(value).toLocaleLowerCase().includes(clean(filter.value).toLocaleLowerCase());
    }));
    const sort = settings.sort;
    const column = columns.find(c => c.key === sort?.key);
    if (!column || column.type === 'actions') return filtered;
    return filtered.map((row,index) => ({row,index})).sort((a,b) => {
      let av = column.sortValue ? column.sortValue(a.row) : getValue(a.row,column), bv = column.sortValue ? column.sortValue(b.row) : getValue(b.row,column);
      if (column.type === 'number') { av = numeric(av); bv = numeric(bv); }
      else { av = clean(av); bv = clean(bv); }
      const am = av == null || av === '' || av === '—', bm = bv == null || bv === '' || bv === '—';
      if (am || bm) return am === bm ? a.index-b.index : am ? 1 : -1;
      const comparison = column.type === 'number' ? av-bv : av.localeCompare(bv,undefined,{sensitivity:'base',numeric:true});
      return (sort.direction === 'desc' ? -comparison : comparison) || a.index-b.index;
    }).map(item => item.row);
  }
  if (typeof module !== 'undefined' && module.exports) module.exports = {numeric,selectRows,categoryChoices};
  if (!root.document) return;

  const entries = new Map();
  let menu = null, menuAnchor = null, clearAllHandler = null, headerFilterZoomTimer = 0, headerFilterZoomOriginalContent = null, headerFilterMenuScale = 1;
  let floatingHost=null,floatingEntry=null,floatingTable=null,floatingWrapper=null,floatingCloneTable=null,floatingCloneHead=null,floatingFrame=0;
  function defaults() { return {sort:null,filters:{},order:[],defaultOrder:[],widths:{}}; }
  function load(id) {
    try { const data=JSON.parse(localStorage.getItem(prefix+id)),settings={...defaults(),...data,filters:data?.filters||{},defaultOrder:Array.isArray(data?.defaultOrder)?data.defaultOrder:[],widths:data?.widths&&typeof data.widths==='object'?data.widths:{}};if(settings.defaultOrder.length)settings.order=[...settings.defaultOrder];return settings; }
    catch { return defaults(); }
  }
  function persist(entry) { try { localStorage.setItem(prefix+(entry.storageId||entry.id),JSON.stringify(entry.settings)); } catch {} }
  function closeMenu() { if(menu)menu.remove();menu=null;menuAnchor?.setAttribute('aria-expanded','false');menuAnchor=null; }
  function restorePageZoomAfterHeaderFilter() {
    const nav=root.navigator||{},ios=/iPhone|iPad|iPod/i.test(nav.userAgent||'')||(nav.platform==='MacIntel'&&nav.maxTouchPoints>1);
    if(!ios)return;
    const viewport=root.document.querySelector('meta[name="viewport"]'),visual=root.visualViewport;if(!viewport||!visual)return;
    if(visual.scale<=headerFilterMenuScale+0.03)return;
    const original=headerFilterZoomOriginalContent||viewport.getAttribute('content')||'width=device-width, initial-scale=1',temporary=original.replace(/(?:,\s*maximum-scale\s*=\s*[^,]+)/i,'')+', maximum-scale='+Math.max(1,headerFilterMenuScale);
    headerFilterZoomOriginalContent=original;viewport.setAttribute('content',temporary);if(headerFilterZoomTimer)root.clearTimeout(headerFilterZoomTimer);
    const started=Date.now(),finish=()=>{if(visual.scale<=headerFilterMenuScale+0.03||Date.now()-started>=1200){if(viewport.getAttribute('content')===temporary)viewport.setAttribute('content',original);headerFilterZoomOriginalContent=null;headerFilterZoomTimer=0;return}headerFilterZoomTimer=root.setTimeout(finish,50)};
    headerFilterZoomTimer=root.setTimeout(finish,50);
  }
  function button(label, callback, cls='secondary') {
    const b=document.createElement('button');b.type='button';b.textContent=label;b.className=cls;b.onclick=callback;return b;
  }
  function register(id, types, options={}) {
    const columns=types.map((type,index)=>({key:'c'+index,...(typeof type==='string'?{type}:type)}));
    const storageId=options.version?id+':'+options.version:id;
    const settings=load(storageId);
    const sourceDefaultOrder=Array.isArray(options.defaultOrder)?options.defaultOrder:[];
    if(sourceDefaultOrder.length&&options.defaultOrderVersion&&settings.projectDefaultVersion!==options.defaultOrderVersion){settings.defaultOrder=[...sourceDefaultOrder];settings.order=[...sourceDefaultOrder];settings.projectDefaultVersion=options.defaultOrderVersion;}
    // Old text searches are not exact category selections. Keep sorting and column order.
    for(const column of columns)if(column.type==='category'&&settings.filters[column.key]&&!Array.isArray(settings.filters[column.key].values))delete settings.filters[column.key];
    entries.set(id,{id,storageId,columns,settings,page:0,pageSize:30,...options});
  }
  function validOrder(entry) {
    const keys=entry.columns.map(c=>c.key);
    return [...new Set(entry.settings.order.filter(k=>keys.includes(k))),...keys].filter((k,i,a)=>a.indexOf(k)===i);
  }
  function headerLabel(th) { const trigger=th.querySelector('.column-trigger');return trigger?.firstChild?.textContent?.trim()||th.textContent.trim(); }
  function cellValue(row,column) {
    const cell=[...row.cells].find(c=>c.dataset.column===column.key);
    if(!cell)return null;
    if(cell.dataset.value!=null)return cell.dataset.value;
    if(cell.querySelector('select')) {
      const saved=cell.querySelector('small')?.textContent||'';
      return saved.startsWith('No decision')?'':saved;
    }
    if(column.type==='date') {
      const date=cell.textContent.match(/\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}:\d{2})?/);
      return date?date[0]:null;
    }
    return cell.textContent;
  }
  function stickyRoot(entry) { const dialog=entry.table.closest('dialog');return dialog?.open?dialog:document.body; }
  function ensureFloatingHost(entry) {
    const rootNode=stickyRoot(entry);
    if(floatingHost&&floatingHost.parentElement!==rootNode) {
      if(menuAnchor&&floatingHost.contains(menuAnchor))closeMenu();
      floatingHost.remove();floatingHost=null;floatingCloneTable=null;floatingCloneHead=null;
    }
    if(!floatingHost) { floatingHost=document.createElement('div');floatingHost.className='table-sticky-header';floatingHost.hidden=true;rootNode.append(floatingHost); }
  }
  function copyHeaderAppearance(source,target) {
    const computed=getComputedStyle(source);
    for(const property of ['backgroundColor','color','boxShadow','fontFamily','fontSize','fontWeight','letterSpacing','textAlign','textTransform','whiteSpace','padding','borderBottom','lineHeight'])target.style[property]=computed[property];
  }
  function bindFloatingControls(entry,head,cloneTable) {
    for(const th of head.rows[0]?.cells||[]) {
      const column=entry.columns.find(item=>item.key===th.dataset.column);if(!column)continue;
      const trigger=th.querySelector('.column-trigger');
      if(trigger)trigger.onclick=e=>{e.preventDefault();openMenu(entry,column,trigger);};
      const resize=th.querySelector('.column-resize-handle');if(resize)bindColumnResize(entry,column,resize);
      const handle=th.querySelector('.column-grip');if(!handle)continue;
      let pointerStart=null;
      handle.onpointerdown=e=>{if(e.button!==0)return;e.preventDefault();closeMenu();pointerStart={x:e.clientX,y:e.clientY};handle.setPointerCapture(e.pointerId);};
      handle.onpointermove=e=>{if(!pointerStart||Math.hypot(e.clientX-pointerStart.x,e.clientY-pointerStart.y)<6)return;cloneTable.querySelectorAll('.drop-column').forEach(node=>node.classList.remove('drop-column'));const target=document.elementFromPoint(e.clientX,e.clientY)?.closest('th');if(target?.closest('table')===cloneTable)target.classList.add('drop-column');};
      handle.onpointerup=e=>{if(!pointerStart)return;const moved=Math.hypot(e.clientX-pointerStart.x,e.clientY-pointerStart.y)>=6;pointerStart=null;const target=document.elementFromPoint(e.clientX,e.clientY)?.closest('th');cloneTable.querySelectorAll('.drop-column').forEach(node=>node.classList.remove('drop-column'));if(handle.hasPointerCapture(e.pointerId))handle.releasePointerCapture(e.pointerId);if(moved&&target?.closest('table')===cloneTable)move(entry,column.key,target.dataset.column);};
      handle.onpointercancel=()=>{pointerStart=null;cloneTable.querySelectorAll('.drop-column').forEach(node=>node.classList.remove('drop-column'));};
    }
  }
  function syncFloatingHeader(entry) {
    if(floatingEntry!==entry||!floatingHost||!floatingCloneTable||!floatingCloneHead||!entry.table?.isConnected)return;
    const wrapper=entry.table.closest('.table-wrap')||entry.table.parentElement,wrapperRect=wrapper.getBoundingClientRect(),head=entry.table.tHead,headRect=head.getBoundingClientRect();
    const sourceCells=[...(head.rows[0]?.cells||[])],cloneCells=[...(floatingCloneHead.rows[0]?.cells||[])];let measuredWidth=0;
    sourceCells.forEach((source,index)=>{const clone=cloneCells[index];if(!clone)return;clone.hidden=source.hidden;const width=source.hidden?0:source.getBoundingClientRect().width;clone.style.width=width+'px';clone.style.minWidth=width+'px';clone.style.maxWidth=width+'px';measuredWidth+=width;});
    const dialog=entry.table.closest('dialog'),dialogRect=dialog?.open?dialog.getBoundingClientRect():null,dialogBorder=dialogRect?parseFloat(getComputedStyle(dialog).borderTopWidth)||0:0,top=dialogRect?dialogRect.top+dialogBorder:0;
    floatingHost.style.left=wrapperRect.left+'px';floatingHost.style.top=top+'px';floatingHost.style.width=wrapper.clientWidth+'px';floatingHost.style.height=headRect.height+'px';
    floatingCloneTable.style.width=Math.max(entry.table.offsetWidth,entry.table.scrollWidth,measuredWidth)+'px';floatingCloneTable.style.transform='translateX(-'+wrapper.scrollLeft+'px)';
    if(entry.id==='stock-history-rows')for(const cell of floatingCloneHead.rows[0]?.cells||[]){const pinned=cell.classList.contains('history-sticky-first')||cell.classList.contains('history-sticky-second');cell.style.position=pinned?'relative':'';cell.style.zIndex=cell.classList.contains('history-sticky-first')?'9':cell.classList.contains('history-sticky-second')?'8':'';cell.style.transform=pinned?'translateX('+wrapper.scrollLeft+'px)':'';}
  }
  function syncPinnedColumns(entry) {
    if(entry.id!=='stock-history-rows'||!entry.table?.tHead)return;
    const visible=[...entry.table.tHead.rows[0].cells].filter(cell=>!cell.hidden),first=visible[0]?.dataset.column,second=visible[1]?.dataset.column;
    for(const cell of entry.table.tHead.rows[0].cells){cell.classList.toggle('history-sticky-first',!!first&&cell.dataset.column===first);cell.classList.toggle('history-sticky-second',!!second&&cell.dataset.column===second);}
    for(const row of entry.body.rows)for(const cell of row.cells){cell.classList.toggle('history-sticky-first',!!first&&cell.dataset.column===first);cell.classList.toggle('history-sticky-second',!!second&&cell.dataset.column===second);}
    const measured=first?entry.heads.get(first)?.getBoundingClientRect().width:0,stored=first?Number(entry.settings.widths?.[first]):0,firstWidth=measured||stored||220;entry.table.style.setProperty('--history-first-column-width',Math.max(0,firstWidth)+'px');
  }
  function applyColumnWidths(entry) {
    if(!entry.table)return;const widths=entry.settings.widths||{},active=Object.keys(widths).some(key=>Number.isFinite(Number(widths[key]))&&Number(widths[key])>=64);let total=0;
    for(const [key,th] of entry.heads||[]){const width=active?Number(widths[key]):null,valid=Number.isFinite(width)&&width>=64;for(const cell of [th,...[...entry.body.rows].map(row=>[...row.cells].find(item=>item.dataset.column===key)).filter(Boolean)]){if(valid){cell.style.width=width+'px';cell.style.minWidth=width+'px';cell.style.maxWidth=width+'px';}else{cell.style.removeProperty('width');cell.style.removeProperty('min-width');cell.style.removeProperty('max-width');}}if(!th.hidden)total+=valid?width:(th.getBoundingClientRect().width||0);}
    entry.table.classList.toggle('columns-resized',active);if(active){entry.table.style.tableLayout='fixed';entry.table.style.width=total+'px';}else{entry.table.style.removeProperty('table-layout');entry.table.style.removeProperty('width');}syncPinnedColumns(entry);
  }
  function bindColumnResize(entry,column,handle) {
    handle.onpointerdown=e=>{if(e.pointerType==='mouse'&&e.button!==0)return;const th=entry.heads.get(column.key);if(!th)return;e.preventDefault();e.stopPropagation();closeMenu();const widths={...(entry.settings.widths||{})};for(const [key,head] of entry.heads)if(!Number.isFinite(Number(widths[key]))||Number(widths[key])<64){const measured=head.getBoundingClientRect().width;if(measured>=1)widths[key]=Math.max(64,Math.min(700,measured));}const startWidth=Number(widths[column.key])||th.getBoundingClientRect().width;entry.settings.widths=widths;handle._resizeState={pointerId:e.pointerId,startX:e.clientX,startWidth};handle.setPointerCapture?.(e.pointerId);};
    handle.onpointermove=e=>{const state=handle._resizeState;if(!state||e.pointerId!==state.pointerId)return;e.preventDefault();entry.settings.widths[column.key]=Math.round(Math.max(64,Math.min(700,state.startWidth+e.clientX-state.startX)));applyColumnWidths(entry);if(floatingEntry===entry)syncFloatingHeader(entry);};
    const finish=e=>{if(!handle._resizeState||e.pointerId!==handle._resizeState.pointerId)return;handle._resizeState=null;if(handle.hasPointerCapture?.(e.pointerId))handle.releasePointerCapture(e.pointerId);persist(entry);scheduleFloatingHeader();};handle.onpointerup=finish;handle.onpointercancel=finish;
    handle.onkeydown=e=>{if(e.key!=='ArrowLeft'&&e.key!=='ArrowRight')return;e.preventDefault();const widths={...(entry.settings.widths||{})};for(const [key,head] of entry.heads)if(!Number.isFinite(Number(widths[key]))||Number(widths[key])<64)widths[key]=Math.max(64,Math.min(700,head.getBoundingClientRect().width));widths[column.key]=Math.max(64,Math.min(700,(Number(widths[column.key])||entry.heads.get(column.key).getBoundingClientRect().width)+(e.key==='ArrowRight'?12:-12)));entry.settings.widths=widths;applyColumnWidths(entry);persist(entry);if(floatingEntry===entry)syncFloatingHeader(entry);};
  }
  function rebuildFloatingHeader(entry) {
    if(floatingEntry!==entry||!floatingHost||!entry.table?.tHead)return;
    if(menuAnchor&&floatingHost.contains(menuAnchor))closeMenu();
    const cloneTable=entry.table.cloneNode(false);cloneTable.removeAttribute('id');cloneTable.dataset.floatingTable=entry.id;cloneTable.style.tableLayout='fixed';cloneTable.style.margin='0';
    const cloneHead=entry.table.tHead.cloneNode(true);cloneTable.append(cloneHead);floatingHost.replaceChildren(cloneTable);floatingCloneTable=cloneTable;floatingCloneHead=cloneHead;
    const sourceCells=[...(entry.table.tHead.rows[0]?.cells||[])],cloneCells=[...(cloneHead.rows[0]?.cells||[])];sourceCells.forEach((source,index)=>{const clone=cloneCells[index];if(!clone)return;copyHeaderAppearance(source,clone);for(const selector of ['.column-trigger','.column-grip','.column-indicator','.column-resize-handle']){const a=source.querySelector(selector),b=clone.querySelector(selector);if(a&&b)copyHeaderAppearance(a,b);}});
    bindFloatingControls(entry,cloneHead,cloneTable);syncFloatingHeader(entry);
  }
  function refreshFloatingHeader(entry) { if(floatingEntry===entry&&!floatingHost?.hidden)rebuildFloatingHeader(entry); }
  function hideFloatingHeader() {
    if(floatingHost&&!floatingHost.hidden){if(menuAnchor&&floatingHost.contains(menuAnchor))closeMenu();floatingHost.hidden=true;}
    floatingEntry=null;floatingTable=null;floatingWrapper=null;
  }
  function updateFloatingHeader() {
    let active=null;const openDialog=document.querySelector('dialog[open]');
    for(const entry of entries.values()) {
      const table=entry.table;if(!table?.isConnected||!table.tHead||openDialog&&table.closest('dialog')!==openDialog)continue;
      const dialog=table.closest('dialog');if(dialog&&!dialog.open)continue;
      const head=table.tHead,headRect=head.getBoundingClientRect(),tableRect=table.getBoundingClientRect(),headHeight=headRect.height;
      if(!headHeight||getComputedStyle(head).display==='none')continue;
      const dialogRect=dialog?.open?dialog.getBoundingClientRect():null,top=dialogRect?dialogRect.top+(parseFloat(getComputedStyle(dialog).borderTopWidth)||0):0;
      if(headRect.top>=top||tableRect.bottom<=top+headHeight||headRect.left>=window.innerWidth||headRect.right<=0)continue;
      if(!active||headRect.top>active.headTop)active={entry,table,wrapper:table.closest('.table-wrap')||table.parentElement,headTop:headRect.top};
    }
    if(!active){hideFloatingHeader();return;}
    if(floatingEntry!==active.entry||floatingTable!==active.table||floatingWrapper!==active.wrapper){
      if(menuAnchor&&floatingHost?.contains(menuAnchor))closeMenu();floatingEntry=active.entry;floatingTable=active.table;floatingWrapper=active.wrapper;ensureFloatingHost(active.entry);
      const header=active.entry.table.tHead;if(!header||getComputedStyle(header).display==='none'){hideFloatingHeader();return;}
      rebuildFloatingHeader(active.entry);
    }
    floatingHost.hidden=false;syncFloatingHeader(active.entry);
  }
  function scheduleFloatingHeader() { if(floatingFrame)return;floatingFrame=requestAnimationFrame(()=>{floatingFrame=0;updateFloatingHeader();}); }

  function setStatus(entry,totalRows=0) {
    if(!entry.toolbar)return;
    const count=Object.keys(entry.settings.filters).length;
    const column=entry.columns.find(c=>c.key===entry.settings.sort?.key);
    entry.status.textContent=[column?`${column.label}: ${entry.settings.sort.direction==='asc'?'↑':'↓'}`:'Default sorting',count?`${count} column filter${count>1?'s':''}`:'No column filters'].join(' · ');
    entry.toolbar.querySelector('[data-clear-sort]').disabled=!entry.settings.sort;
    entry.toolbar.querySelector('[data-clear-filters]').disabled=!count;
    if(entry.pageControls){entry.pageCount=Math.max(1,Math.ceil(totalRows/entry.pageSize));entry.page=Math.min(entry.page,entry.pageCount-1);entry.pageStatus.textContent=`Page ${entry.page+1} of ${entry.pageCount} · ${totalRows} rows`;entry.firstPage.disabled=entry.page===0;entry.previousPage.disabled=entry.page===0;entry.nextPage.disabled=entry.page>=entry.pageCount-1;entry.lastPage.disabled=entry.page>=entry.pageCount-1;}
    entry.columns.forEach(c=>{
      const th=entry.heads.get(c.key),active=entry.settings.sort?.key===c.key;
      if(!th)return;
      th.setAttribute('aria-sort',active?(entry.settings.sort.direction==='asc'?'ascending':'descending'):'none');
      const mark=th.querySelector('.column-indicator');
      mark.textContent=(active?(entry.settings.sort.direction==='asc'?' ↑':' ↓'):' ▾')+(entry.settings.filters[c.key]?' •':'');
      th.classList.toggle('column-active',active||!!entry.settings.filters[c.key]);
    });
    refreshFloatingHeader(entry);
  }
  function reorder(entry) {
    const order=validOrder(entry), header=entry.table.tHead.rows[0];
    const labels=entry.columnLabels||[],byLabel=new Map();
    entry.columns.forEach((column,index)=>{if(labels[index])byLabel.set(labels[index],column);if(column.label)byLabel.set(column.label,column);});
    const heads=new Map();
    [...header.cells].forEach((th,index)=>{
      const label=headerLabel(th),column=byLabel.get(label)||entry.columns.find(c=>c.key===th.dataset.column)||entry.columns[index];
      if(column){column.label=labels[entry.columns.indexOf(column)]||column.label||label||'Actions';th.dataset.column=column.key;heads.set(column.key,th);}
    });
    entry.heads=heads;
    for(const node of [...header.childNodes])if(node.nodeType!==1)node.remove();
    const visibleOrder=order.filter(key=>entry.heads.has(key));
    for(const th of [...header.cells])th.hidden=!visibleOrder.includes(th.dataset.column);
    for(const key of visibleOrder)header.append(entry.heads.get(key));
    for(const row of entry.body.rows) {
      if(row.cells.length!==entry.columns.length)continue;
      const cells=new Map([...row.cells].map(c=>[c.dataset.column,c]));
      for(const [key,cell] of cells)cell.hidden=!entry.heads.has(key);
      for(const key of visibleOrder)if(cells.has(key))row.append(cells.get(key));
    }
  }
  function applyDOM(entry) {
    const rows=[...entry.body.rows];
    rows.forEach((row,index)=>{
      if(row.dataset.tableEmpty) {row.remove();return;}
      if(row.cells.length!==entry.columns.length)return;
      if(row.dataset.originalOrder==null)row.dataset.originalOrder=index;
      [...row.cells].forEach((cell,i)=>{if(!cell.dataset.column)cell.dataset.column=entry.columns[i]?.key||'c'+i;});
    });
    if(!entry.external) {
      const data=rows.filter(r=>!r.dataset.tableEmpty&&r.cells.length===entry.columns.length).sort((a,b)=>Number(a.dataset.originalOrder)-Number(b.dataset.originalOrder));
      const chosen=selectRows(data,entry.columns,entry.settings,cellValue),pageCount=Math.max(1,Math.ceil(chosen.length/entry.pageSize));
      entry.page=Math.min(entry.page,pageCount-1);entry.pageCount=pageCount;
      const pageRows=chosen.slice(entry.page*entry.pageSize,(entry.page+1)*entry.pageSize),included=new Set(pageRows);
      for(const row of data)row.hidden=!included.has(row);
      for(const row of chosen)entry.body.append(row);
      for(const row of data)if(!included.has(row))entry.body.append(row);
      if(data.length&&!chosen.length) {
        const empty=document.createElement('tr');empty.dataset.tableEmpty='true';
        const cell=document.createElement('td');cell.colSpan=entry.columns.length;cell.textContent='No rows match these column filters.';empty.append(cell);entry.body.append(empty);
      }
      reorder(entry);applyColumnWidths(entry);setStatus(entry,chosen.length);return;
    }
    reorder(entry);applyColumnWidths(entry);setStatus(entry);
  }
  function refresh(entry,resetPage=true) {
    closeMenu();if(resetPage)entry.page=0;persist(entry);
    if(entry.external&&entry.onChange)entry.onChange(resetPage);
    else applyDOM(entry);
  }
  function move(entry,key,target) {
    const order=validOrder(entry),from=order.indexOf(key),to=order.indexOf(target);
    if(from<0||to<0||from===to)return;
    order.splice(from,1);order.splice(to,0,key);entry.settings.order=order;refresh(entry,false);
  }
  function categoryControls(entry,column,filter) {
    const rows=entry.external?(entry.rows?.()||[]):[...entry.body.rows].filter(row=>!row.dataset.tableEmpty&&row.cells.length===entry.columns.length);
    const options=categoryChoices({...column,options:[...(column.options||[]),...(filter.values||[])]},rows,entry.getValue||cellValue);
    const hint=document.createElement('p');hint.className='category-hint';hint.textContent='Select one or more values, then apply. No selection shows all values.';menu.append(hint);
    const group=document.createElement('fieldset');group.className='category-options';
    const legend=document.createElement('legend');legend.textContent='Values — '+column.label;group.append(legend);
    const count=document.createElement('span');count.className='category-count';count.setAttribute('aria-live','polite');
    const checks=[];
    const updateCount=()=>{const n=checks.filter(check=>check.checked).length;count.textContent=n?`${n} selected`:'All values · no filter';};
    for(const value of options) {
      const label=document.createElement('label');label.className='category-option';
      const input=document.createElement('input');input.type='checkbox';input.value=value;input.checked=!!filter.values?.includes(value);
      const text=document.createElement('span');text.textContent=value;
      input.onchange=updateCount;checks.push(input);label.append(input,text);group.append(label);
    }
    if(!options.length){const empty=document.createElement('p');empty.textContent='No values available yet.';group.append(empty);}
    const apply=()=>{
      const values=checks.filter(check=>check.checked).map(check=>check.value);
      if(values.length)entry.settings.filters[column.key]={op:'in',values};
      else delete entry.settings.filters[column.key];
      restorePageZoomAfterHeaderFilter();refresh(entry);
    };
    group.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();apply();}};
    const controls=document.createElement('div');controls.className='category-actions';
    const clear=button('Clear all',()=>{const hadFilter=!!entry.settings.filters[column.key];if(hadFilter)restorePageZoomAfterHeaderFilter();delete entry.settings.filters[column.key];refresh(entry);});clear.addEventListener('pointerdown',()=>{if(entry.settings.filters[column.key])restorePageZoomAfterHeaderFilter()});
    controls.append(button('Select all',()=>{checks.forEach(check=>check.checked=true);updateCount();}),clear);
    const applyButton=button('Apply selection',apply,'primary');applyButton.addEventListener('pointerdown',restorePageZoomAfterHeaderFilter);menu.append(controls,group,count,applyButton);updateCount();
  }
  function openMenu(entry,column,anchor) {
    closeMenu();
    headerFilterMenuScale=Number(root.visualViewport?.scale)||1;
    menuAnchor=anchor;anchor.setAttribute('aria-expanded','true');
    menu=document.createElement('section');menu.className='column-menu';menu.setAttribute('aria-label',column.label+' column controls');
    const title=document.createElement('strong');title.textContent=column.label;menu.append(title);
    const close=button('×',closeMenu,'column-menu-close');close.setAttribute('aria-label','Close column controls');menu.append(close);
    if(column.type!=='actions') {
      const filter=entry.settings.filters[column.key]||{};
      if(column.type==='category')categoryControls(entry,column,filter);
      else {
      const label=document.createElement('label');label.textContent=column.type==='number'?'Number filter':column.type==='date'?'Search date / time':'Search this column';
      const input=document.createElement('input');input.type=column.type==='number'?'number':'search';input.step='any';input.value=filter.value??'';input.setAttribute('aria-label',label.textContent+' — '+column.label);
      let operator;
      if(column.type==='number') {
        operator=document.createElement('select');operator.setAttribute('aria-label','Comparison — '+column.label);
        for(const [value,text] of [['gt','Greater than (>)'],['lt','Less than (<)']]){const opt=new Option(text,value);operator.append(opt);}
        operator.value=filter.op||'gt';menu.append(operator);
      }
      label.append(input);menu.append(label);
      const apply=()=>{
        if(!input.checkValidity()){input.reportValidity();return;}
        if(clean(input.value)==='')delete entry.settings.filters[column.key];
        else entry.settings.filters[column.key]={value:input.value,op:operator?.value||'contains'};
        restorePageZoomAfterHeaderFilter();refresh(entry);
      };
      input.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();apply();}};
      const applyButton=button('Apply filter',apply);applyButton.addEventListener('pointerdown',restorePageZoomAfterHeaderFilter);menu.append(applyButton);
      }
      const labels=column.type==='number'?['Ascending · smallest first','Descending · largest first']:column.type==='date'?['Ascending · oldest first','Descending · newest first']:['A–Z · alphabetical up','Z–A · alphabetical down'];
      labels.forEach((label,i)=>menu.append(button(label,()=>{entry.settings.sort={key:column.key,direction:i?'desc':'asc'};refresh(entry);})));
      const clear=button('Clear this column',()=>{const hadFilter=!!entry.settings.filters[column.key];if(hadFilter)restorePageZoomAfterHeaderFilter();delete entry.settings.filters[column.key];if(entry.settings.sort?.key===column.key)entry.settings.sort=null;refresh(entry);});clear.addEventListener('pointerdown',()=>{if(entry.settings.filters[column.key])restorePageZoomAfterHeaderFilter()});menu.append(clear);
    }
    const order=validOrder(entry),index=order.indexOf(column.key),moves=document.createElement('div');moves.className='column-moves';
    const left=button('← Move left',()=>move(entry,column.key,order[index-1]));left.disabled=index===0;
    const right=button('Move right →',()=>move(entry,column.key,order[index+1]));right.disabled=index===order.length-1;moves.append(left,right);menu.append(moves);
    (entry.table.closest('dialog')||document.body).append(menu);
    const rect=anchor.getBoundingClientRect();menu.style.left=Math.max(8,Math.min(rect.left,window.innerWidth-menu.offsetWidth-8))+'px';
    menu.style.top=Math.max(8,Math.min(rect.bottom+5,window.innerHeight-menu.offsetHeight-8))+'px';
    menu.querySelector('input')?.focus();
  }
  function enhance(id) {
    const entry=entries.get(id),body=document.getElementById(id);
    if(!entry||!body)return;
    const table=body.closest('table');
    if(entry.table!==table) {
      entry.pinResizeObserver?.disconnect();entry.table=table;entry.body=body;entry.heads=new Map();table.classList.add('enhanced-table');if(typeof ResizeObserver==='function'){entry.pinResizeObserver=new ResizeObserver(()=>{syncPinnedColumns(entry);scheduleFloatingHeader();});entry.pinResizeObserver.observe(table);const wrapper=table.closest('.table-wrap');if(wrapper)entry.pinResizeObserver.observe(wrapper);}
      const labels=entry.columnLabels||[],byLabel=new Map(labels.map((label,index)=>[label,entry.columns[index]]));
      entry.columns.forEach(column=>{if(column.label)byLabel.set(column.label,column);});
      [...table.tHead.rows[0].cells].forEach((th,index)=>{
        const label=headerLabel(th),column=byLabel.get(label)||entry.columns.find(c=>c.key===th.dataset.column)||entry.columns[index];if(!column)return;
        column.label=labels[entry.columns.indexOf(column)]||column.label||label||'Actions';th.textContent='';th.dataset.column=column.key;entry.heads.set(column.key,th);
        const handle=document.createElement('span');handle.textContent='⠿';handle.className='column-grip';handle.draggable=false;handle.title='Hold and drag to move '+column.label;handle.setAttribute('aria-hidden','true');
        let pointerStart=null;
        handle.onpointerdown=e=>{
          if(e.button!==0)return;e.preventDefault();closeMenu();
          pointerStart={x:e.clientX,y:e.clientY};handle.setPointerCapture(e.pointerId);
        };
        handle.onpointermove=e=>{
          if(!pointerStart||Math.hypot(e.clientX-pointerStart.x,e.clientY-pointerStart.y)<6)return;
          table.querySelectorAll('.drop-column').forEach(x=>x.classList.remove('drop-column'));
          const target=document.elementFromPoint(e.clientX,e.clientY)?.closest('th');
          if(target?.closest('table')===table)target.classList.add('drop-column');
        };
        handle.onpointerup=e=>{
          if(!pointerStart)return;
          const moved=Math.hypot(e.clientX-pointerStart.x,e.clientY-pointerStart.y)>=6;
          pointerStart=null;const target=document.elementFromPoint(e.clientX,e.clientY)?.closest('th');
          table.querySelectorAll('.drop-column').forEach(x=>x.classList.remove('drop-column'));
          if(handle.hasPointerCapture(e.pointerId))handle.releasePointerCapture(e.pointerId);
          if(moved&&target?.closest('table')===table)move(entry,column.key,target.dataset.column);
        };
        handle.onpointercancel=()=>{pointerStart=null;table.querySelectorAll('.drop-column').forEach(x=>x.classList.remove('drop-column'));};
        const trigger=button(column.label,()=>openMenu(entry,column,trigger),'column-trigger');trigger.setAttribute('aria-label',column.label+' column options');trigger.setAttribute('aria-expanded','false');
        const indicator=document.createElement('span');indicator.className='column-indicator';indicator.setAttribute('aria-hidden','true');trigger.append(indicator);th.append(handle,trigger);
        if(entry.resizable){const resize=document.createElement('button');resize.type='button';resize.className='column-resize-handle';resize.setAttribute('aria-label','Resize '+column.label+' column');resize.title='Drag to resize '+column.label+'; use left/right arrow keys for small adjustments';bindColumnResize(entry,column,resize);th.append(resize);}
      });
      const toolbar=document.createElement('div');toolbar.className='table-toolbar';toolbar.setAttribute('aria-label',(entry.label||id)+' table controls');
      const sort=button('Clear sorting',()=>{entry.settings.sort=null;refresh(entry);});sort.dataset.clearSort='true';
      const filters=button('Clear filters',()=>{entry.settings.filters={};refresh(entry);});filters.dataset.clearFilters='true';
      const clearSortAndFilters=button('Clear all',()=>{if(clearAllHandler)clearAllHandler();else{entry.settings.sort=null;entry.settings.filters={};refresh(entry);}});clearSortAndFilters.dataset.clearSortAndFilters='true';
      const columns=button('Original default',()=>{entry.settings.defaultOrder=[];entry.settings.order=[];refresh(entry,false);});
      const saveDefault=button('Save current order as default',()=>{entry.settings.defaultOrder=validOrder(entry);entry.settings.order=[...entry.settings.defaultOrder];refresh(entry,false);});
      const reset=button('Reset table',()=>{const defaultOrder=[...entry.settings.defaultOrder];entry.settings={...defaults(),defaultOrder,order:[...defaultOrder]};refresh(entry);});
      entry.status=document.createElement('span');entry.status.className='table-status';toolbar.append(sort,filters,clearSortAndFilters,saveDefault,columns,reset);if(entry.resizable)toolbar.append(button('Default widths',()=>{entry.settings.widths={};refresh(entry);}));
      if(!entry.external){const controls=document.createElement('div');controls.className='table-page-controls';entry.firstPage=button('First page',()=>{entry.page=0;applyDOM(entry);});entry.previousPage=button('Previous',()=>{entry.page=Math.max(0,entry.page-1);applyDOM(entry);});entry.pageStatus=document.createElement('span');entry.pageStatus.className='table-page-status';entry.nextPage=button('Next',()=>{entry.page=Math.min((entry.pageCount||1)-1,entry.page+1);applyDOM(entry);});entry.lastPage=button('Last page',()=>{entry.page=Math.max(0,(entry.pageCount||1)-1);applyDOM(entry);});controls.append(entry.firstPage,entry.previousPage,entry.pageStatus,entry.nextPage,entry.lastPage);toolbar.append(controls);entry.pageControls=controls;}
      toolbar.append(entry.status);table.parentElement.before(toolbar);entry.toolbar=toolbar;
    }
    applyDOM(entry);
    scheduleFloatingHeader();
  }
  function enhanceAll(){for(const id of entries.keys())enhance(id);}
  function resetAll(kind) {
    closeMenu();
    for(const entry of entries.values()){
      if(kind==='sort')entry.settings.sort=null;
      else if(kind==='filters')entry.settings.filters={};
      else if(kind==='sort-and-filters'){entry.settings.sort=null;entry.settings.filters={};}
      else if(kind==='order')entry.settings.order=[...(entry.settings.defaultOrder||[])];
      if(kind!=='order')entry.page=0;
      persist(entry);
      if(entry.table&&entry.table.isConnected){if(entry.external&&entry.onChange)entry.onChange(kind!=='order');else applyDOM(entry);}
    }
  }
  document.addEventListener('pointerdown',e=>{if(menu&&!menu.contains(e.target)&&!e.target.closest('.column-trigger'))closeMenu();});
  document.addEventListener('keydown',e=>{if(e.key==='Escape'&&menu){e.preventDefault();e.stopPropagation();closeMenu();}},true);
  window.addEventListener('resize',()=>{closeMenu();scheduleFloatingHeader();});
  window.addEventListener('scroll',scheduleFloatingHeader,{passive:true});
  document.addEventListener('scroll',scheduleFloatingHeader,true);
  window.visualViewport?.addEventListener('resize',scheduleFloatingHeader);
  window.visualViewport?.addEventListener('scroll',scheduleFloatingHeader);
  function resetView(id){const entry=entries.get(id);if(!entry)return;entry.settings.sort=null;entry.settings.filters={};refresh(entry);}
  function setClearAllHandler(handler){clearAllHandler=typeof handler==='function'?handler:null;}
  root.TableTools={register,enhance,enhanceAll,resetAll,resetView,setClearAllHandler,showFirstPage(id){const entry=entries.get(id);if(!entry)return;entry.page=0;if(entry.table&&entry.table.isConnected)applyDOM(entry);},query(id,rows,getValue){const e=entries.get(id);return e?selectRows(rows,e.columns,e.settings,getValue):rows;}};
})(typeof window!=='undefined'?window:globalThis);
