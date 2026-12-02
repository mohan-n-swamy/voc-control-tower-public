import {chromium} from '/private/tmp/voc-product-acceptance-qa-tools-20260906/node_modules/playwright/index.mjs';
import assert from 'node:assert/strict';
import fs from 'node:fs';
const browser=await chromium.launch({headless:true,channel:'chrome'});const page=await browser.newPage({acceptDownloads:true});
const seen=[];let hold=false;let pending;
await page.route('**/specialist-360/**',async route=>{
 const u=new URL(route.request().url());seen.push(u);
 if(u.pathname.endsWith('/lookups/cities'))return route.fulfill({json:{cities:['BLR','DEL']}});
 if(u.pathname.endsWith('/lookups/hubs'))return route.fulfill({json:{hubs:u.searchParams.get('city')==='BLR'?[{hub_id:10,hub_name:'Hub BLR'}]:u.searchParams.get('city')==='DEL'?[{hub_id:20,hub_name:'Hub DEL'}]:[{hub_id:10,hub_name:'Hub BLR'},{hub_id:20,hub_name:'Hub DEL'}]}});
 if(u.pathname.endsWith('/_leaderboard'))return route.fulfill({json:{results:[],count:0}});
 if(u.pathname.endsWith('/_search')){
   const p=Number(u.searchParams.get('page')||1);const q=u.searchParams.get('q');
   const results=q==='empty'?[]:Array.from({length:p===1?50:5},(_,i)=>({specialist_id:(p-1)*50+i+1,name:'Learner '+((p-1)*50+i+1),status:'active'}));
   if(hold){hold=false;await new Promise(r=>pending=r)}
   return route.fulfill({json:{results,total:q==='empty'?0:55,count:results.length,page:p,page_size:50,matched_via:'name'}});
 }
 if(u.pathname.endsWith('/_export.csv'))return route.fulfill({headers:{'Content-Type':'text/csv','Content-Disposition':'attachment; filename="synthetic.csv"'},body:'specialist_id\n'+u.searchParams.getAll('specialist_ids').join('\n')+'\n'});
 return route.fulfill({status:503,json:{detail:'synthetic unavailable'}});
});
await page.goto('http://127.0.0.1:15208/dashboard/v2/',{waitUntil:'domcontentloaded'});
await page.evaluate(async()=>{
const {default:R}=await import('/dashboard/v2/node_modules/.vite/deps/react.js');const {default:{createRoot}}=await import('/dashboard/v2/node_modules/.vite/deps/react-dom_client.js');const {E1Search}=await import('/dashboard/v2/src/screens/E1Search.tsx');document.body.innerHTML='<div id="test"></div>';createRoot(document.getElementById('test')).render(R.createElement(E1Search,{chrome:false}));
});
await page.getByText('City: All',{exact:true}).click();await page.getByRole('checkbox',{name:'BLR',exact:true}).check();await page.getByRole('checkbox',{name:'DEL',exact:true}).check();
assert.equal(await page.getByRole('checkbox',{name:'BLR',exact:true}).isChecked(),true);
await page.getByText('Hub: All',{exact:true}).click();await page.getByRole('checkbox',{name:'Hub BLR',exact:true}).check();await page.getByRole('checkbox',{name:'Hub DEL',exact:true}).check();
const input=page.getByPlaceholder('Try: Rajesh, E1234, EMP5678, BLR1006919, 98••••3210 or last 4 digits');
await input.fill('Learner');await page.getByRole('checkbox',{name:'Select FieldSpecialist 1',exact:true}).waitFor();
let query=seen.filter(u=>u.pathname.endsWith('/_search')).at(-1);assert.deepEqual(query.searchParams.getAll('city_codes'),['BLR','DEL']);assert.deepEqual(query.searchParams.getAll('hub_ids'),['10','20']);
await page.getByRole('checkbox',{name:'Select FieldSpecialist 2',exact:true}).check();
let dl=page.waitForEvent('download');await page.getByRole('button',{name:'CSV · 1 selected'}).click();assert.equal(fs.readFileSync(await(await dl).path(),'utf8'),'specialist_id\n2\n');
await page.getByRole('button',{name:'Next',exact:true}).click();await page.getByRole('checkbox',{name:'Select FieldSpecialist 51',exact:true}).waitFor();
dl=page.waitForEvent('download');await page.getByRole('button',{name:'CSV · current page'}).click();assert.equal(fs.readFileSync(await(await dl).path(),'utf8'),'specialist_id\n51\n52\n53\n54\n55\n');
hold=true;await page.getByRole('checkbox',{name:'Include inactive',exact:true}).check();await page.getByText('Searching…',{exact:true}).waitFor();assert.equal(await page.getByText('City: 2 selected',{exact:true}).isVisible(),true);assert.equal(await page.getByRole('button',{name:'CSV · current page'}).isDisabled(),true);while(!pending)await new Promise(r=>setTimeout(r,10));pending();
await page.getByRole('checkbox',{name:'Select FieldSpecialist 1',exact:true}).waitFor();
await page.getByRole('checkbox',{name:'Exclude runners',exact:true}).uncheck();await page.getByRole('checkbox',{name:'Include test hubs',exact:true}).check();await page.getByRole('checkbox',{name:'Select FieldSpecialist 1',exact:true}).waitFor();query=seen.filter(u=>u.pathname.endsWith('/_search')).at(-1);assert.equal(query.searchParams.get('include_inactive'),'true');assert.equal(query.searchParams.get('exclude_runners'),'false');assert.equal(query.searchParams.get('include_test_hubs'),'true');
await page.getByRole('checkbox',{name:'DEL',exact:true}).uncheck();await page.getByRole('checkbox',{name:'Select FieldSpecialist 1',exact:true}).waitFor();assert.equal(await page.getByRole('checkbox',{name:'Hub BLR',exact:true}).isChecked(),true);
await page.getByRole('checkbox',{name:'DEL',exact:true}).check();assert.equal(await page.getByRole('checkbox',{name:'Hub BLR',exact:true}).isChecked(),true);
await page.getByRole('checkbox',{name:'Include inactive',exact:true}).uncheck();await page.getByRole('checkbox',{name:'Exclude runners',exact:true}).check();await page.getByRole('checkbox',{name:'Include test hubs',exact:true}).uncheck();await page.getByRole('checkbox',{name:'Select FieldSpecialist 1',exact:true}).waitFor();query=seen.filter(u=>u.pathname.endsWith('/_search')).at(-1);assert.equal(query.searchParams.get('include_inactive'),'false');assert.equal(query.searchParams.get('exclude_runners'),'true');assert.equal(query.searchParams.get('include_test_hubs'),'false');
await input.fill('empty');await page.getByText('No FieldSpecialist match "empty"',{exact:true}).waitFor();assert.equal(await page.getByText('City: 2 selected',{exact:true}).isVisible(),true);assert.equal(await page.getByRole('button',{name:'CSV · current page'}).isDisabled(),true);
assert.equal(await page.getByRole('button',{name:'All medics',exact:true}).count(),0);console.log('PASS E1 additive geography, gates, loading/empty controls, true page navigation, selected and current-page CSV bytes');await browser.close();
