const assert = require('node:assert/strict');
const {numeric,selectRows,categoryChoices} = require('./static/table-tools.js');
const columns=[{key:'name',type:'text'},{key:'value',type:'number'},{key:'date',type:'date'}];
const rows=[{name:'Zebra',value:100,date:'2026-10-12'},{name:'alpha',value:2,date:'2026-01-02'},{name:'Beta',value:-5,date:null},{name:'Alpha two',value:null,date:'2026-10-16'}];
const query=settings=>selectRows(rows,columns,settings,(r,c)=>r[c.key]);
assert.equal(numeric('₹1,23,456.70'),123456.7);
assert.equal(numeric('-12.50%'),-12.5);
assert.equal(numeric('—'),null);
assert.equal(numeric('not available'),null);
assert.deepEqual(query({sort:{key:'value',direction:'asc'}}).map(r=>r.value),[-5,2,100,null]);
assert.deepEqual(query({sort:{key:'value',direction:'desc'}}).map(r=>r.value),[100,2,-5,null]);
assert.deepEqual(query({sort:{key:'name',direction:'asc'}}).map(r=>r.name),['alpha','Alpha two','Beta','Zebra']);
assert.equal(query({filters:{name:{value:'ALPHA'}}}).length,2);
assert.deepEqual(query({filters:{value:{op:'gt',value:'2'}}}).map(r=>r.name),['Zebra']);
assert.deepEqual(query({filters:{value:{op:'lt',value:'2'}}}).map(r=>r.name),['Beta']);
assert.deepEqual(query({filters:{name:{value:'a'},value:{op:'gt',value:'0'}},sort:{key:'value',direction:'desc'}}).map(r=>r.name),['Zebra','alpha']);
assert.deepEqual(query({sort:{key:'date',direction:'desc'}}).map(r=>r.date),['2026-10-16','2026-10-12','2026-01-02',null]);
assert.deepEqual(query({}),rows);
assert.deepEqual(rows.map(r=>r.value),[100,2,-5,null]);
const large=Array.from({length:100},(_,i)=>({name:'S'+i,value:i}));
assert.equal(selectRows(large,columns,{sort:{key:'value',direction:'desc'}},(r,c)=>r[c.key]).slice(0,30)[0].value,99);
const categoryColumns=[{key:'symbol',type:'text'},{key:'futures',type:'category',options:['Conflicting','Mixed','Supportive','Unwinding','Unavailable']},{key:'coverage',type:'category'},{key:'flow',type:'category'},{key:'score',type:'number'}];
const market=[
  {symbol:'A',futures:'Supportive',coverage:'Cash + futures',flow:'Persistent accumulation',score:75},
  {symbol:'B',futures:'Mixed',coverage:'Cash + futures + options',flow:'Accumulation developing',score:60},
  {symbol:'C',futures:'Conflicting',coverage:'Cash + futures',flow:'Distribution',score:30},
  {symbol:'D',futures:'Unwinding',coverage:'Cash + futures + options',flow:'Demand fading',score:45},
  {symbol:'E',futures:null,coverage:'Cash only',flow:'Mixed / no persistent flow',score:20}
];
const categories=settings=>selectRows(market,categoryColumns,settings,(r,c)=>r[c.key]).map(r=>r.symbol);
assert.deepEqual(categories({filters:{coverage:{values:['Cash + futures']}}}),['A','C'],'Coverage selection must be exact, not a substring.');
assert.deepEqual(categories({filters:{futures:{values:['Supportive','Mixed']}}}),['A','B'],'Selections within one category use OR.');
assert.deepEqual(categories({filters:{futures:{values:['Supportive','Mixed']},coverage:{values:['Cash + futures']}}}),['A'],'Different columns use AND.');
assert.deepEqual(categories({filters:{flow:{values:['Distribution','Demand fading']}}}),['C','D']);
assert.deepEqual(categories({filters:{futures:{values:[]}}}),['A','B','C','D','E'],'No selections restores all rows.');
assert.deepEqual(categories({filters:{futures:{values:['—']}}}),['E'],'Missing values can be selected.');
assert.deepEqual(categories({filters:{coverage:{values:['Cash + futures + options']},score:{op:'gt',value:50}},sort:{key:'score',direction:'desc'}}),['B']);
assert.deepEqual(categories({filters:{futures:{values:['Unavailable']}}}),[],'A category with no current matches returns no rows.');
assert.deepEqual(categoryChoices(categoryColumns[1],market,(r,c)=>r[c.key]),['—','Conflicting','Mixed','Supportive','Unavailable','Unwinding']);
assert.deepEqual(categoryChoices({key:'kind',options:['CE','PE','CE']},[{kind:'Future category'}],(r,c)=>r[c.key]),['CE','Future category','PE'],'Observed categories supplement fixed options.');
const beyondPage=Array.from({length:80},(_,i)=>({futures:i===79?'Supportive':'Mixed',score:i}));
assert.equal(selectRows(beyondPage,categoryColumns,{filters:{futures:{values:['Supportive']}}},(r,c)=>r[c.key]).slice(0,30)[0].score,79,'Category filters run before pagination.');
assert.equal(categoryChoices(categoryColumns[1],beyondPage,(r,c)=>r[c.key]).filter(x=>x==='Supportive').length,1);
assert.deepEqual(categories({filters:{futures:{values:['Mixed']}},sort:{key:'futures',direction:'asc'}}),['B']);
assert.deepEqual(categories({filters:{symbol:{value:'a'},futures:{values:['Supportive']}}}),['A'],'Text search and exact selections combine.');
assert.equal(market[1].coverage,'Cash + futures + options','Filtering does not modify market inputs.');
console.log('30 table checks passed: existing sorts/comparisons plus exact categorical matching, multi-selection, combined filters, clear selection, missing/new values and filtering before pagination.');
