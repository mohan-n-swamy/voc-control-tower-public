// Local Vite only; all APIs intercepted, non-local requests blocked.
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const assert = require('node:assert/strict');
const fs = require('fs');
(async () => {
 const browser = await chromium.launch({executablePath:process.env.CHROME_PATH,headless:true});
 const context = await browser.newContext({viewport:{width:1440,height:1000}, acceptDownloads:true});
 await context.addInitScript(() => localStorage.setItem('TrainingAcademy-tour-seen-v1','1'));
 const results=[], errors=[];
 let watermark='2026-09-05T10:00:00Z', assigned=300, summaryRevision=1;
 const policy=(name)=>({course_name:name,completion_window_days:30,validity_months:null,tier:'Core',dept_mandatory:[],role_mandatory:[],last_edited_by:'Fixture',last_edited_at:'2026-09-05T10:00:00Z'});
 const course=(id)=>({training_id:id,training_name:id==='A'?'Safety A':'Safety B',headcount_assigned:assigned,headcount_adopted:200,headcount_completed:150,headcount_certified:100,module_count:1,ladder_counts:{completed:150},module_funnel:[{module_position:1,module_name:'Safety',people_finished:300}],department_breakdown:[{department:'Logistics',headcount_assigned:assigned,headcount_adopted:200,headcount_completed:150}],last_synced_at:'2026-09-05T10:00:00Z'});
 await context.route('**/*', async route => {
  const req=route.request(), url=new URL(req.url());
  if(url.hostname!=='127.0.0.1') return route.abort();
  if(url.pathname==='/auth/whoami') return route.fulfill({json:{authed:true,email:'fixture@example.test',tier:'rbac_admin'}});
  if(url.pathname.startsWith('/v1/')) {
   if(req.method()==='PUT' && url.pathname.endsWith('/course-config/Safety%20A')) { summaryRevision++; return route.fulfill({json:{...policy('Safety A'),...req.postDataJSON()}}); }
   if(req.method()==='PUT' && url.pathname.includes('/course-config/')) return route.abort();
   if(req.method()!=='GET') return route.fulfill({status:500,json:{detail:'Fixture write failure'}});
   if(url.pathname.endsWith('/sync-status')) return route.fulfill({json:{last_synced_at:watermark,partial:false}});
   if(url.pathname.endsWith('/summary')) return route.fulfill({json:{headcount_assigned:summaryRevision}});
   if(url.pathname.endsWith('/course-config/')) return route.fulfill({json:{courses:[policy('Safety A'),policy('Safety B')],role_options:['specialist'],tier_options:['Core'],dept_options:[]}});
   if(url.pathname.endsWith('/course-blocks')) return route.fulfill({json:{blocks:[]}});
   if(url.pathname.endsWith('/legend')) return route.fulfill({json:{levels:[{level:'not_started',label:'Not Started',description:'Assigned',color:'#98A0A6',rank:0},{level:'incomplete',label:'Incomplete',description:'Pending',color:'#F57C00',rank:1},{level:'completed',label:'Completed',description:'All done',color:'#F7941D',rank:2},{level:'expert_certified',label:'Expert Certified',description:'Expert',color:'#17A578',rank:3}]}});
   if(url.pathname.endsWith('/trainings')) return route.fulfill({json:{trainings:['A','B'].map(id=>({training_id:id,training_name:course(id).training_name})),filter_options:{locations:[],departments:[]}}});
   if(url.pathname.match(/\/trainings\/[AB]\/learners$/)) return route.fulfill({json:{rows:[]}});
   if(url.pathname.match(/\/trainings\/[AB]$/)) return route.fulfill({json:course(url.pathname.split('/').at(-1))});
   if(url.pathname.endsWith('/people/movements')) return route.fulfill({json:{joiners:[{event_id:1,name:'Test Learner',dept:'Logistics',detected_at:'2026-09-05T10:00:00Z',emp_id:'TEST1'}],leavers:[],ghosts:[],review:{unresolved:0,open_conflicts:0,items:[]},generated_at:'2026-09-05T10:00:00Z'}});
   return route.fulfill({json:{}});
  }
  return route.continue();
 });
 const page=await context.newPage(); page.on('pageerror',e=>errors.push(e.message));
 // Use the app's module instance: Vite adds an HMR query after client edits.
 let apiClientUrl; page.on('request',request=>{if(new URL(request.url()).pathname.endsWith('/src/api/client.ts'))apiClientUrl=request.url()});
 const go=async path=> {await page.goto((process.env.ACADEMY_TEST_ORIGIN || 'http://127.0.0.1:15173')+'/dashboard/v2/#TrainingAcademy'+path);};
 const check=async(name,fn)=>{try{await fn();results.push({name,pass:true})}catch(e){results.push({name,pass:false,error:String(e)})}console.log(JSON.stringify(results.at(-1)))};
 await check('deep link course picker remains selected',async()=>{await go('/course/A');await page.locator('#cdPick').click();await page.getByRole('option',{name:'Safety B',exact:true}).click();await page.waitForTimeout(300);assert.equal(await page.locator('#course h1').innerText(),'Safety B');assert.match(await page.locator('#course .head').innerText(),/300 learners assigned/);assert.equal(await page.locator('#course .meter i.h2').count()>0,true)});
 await check('Course refetches after focus advances watermark',async()=>{watermark='2026-09-05T11:00:00Z';assigned=301;await page.waitForTimeout(5100);await page.evaluate(()=>window.dispatchEvent(new Event('focus')));await page.getByText('301 learners assigned, 1 modules in this course.',{exact:true}).waitFor();assert.match(await page.locator('#course .head').innerText(),/301 learners assigned/)});
 await check('all collapsed section PNG downloads expand real target',async()=>{await go('/people');await page.getByRole('button',{name:'Download New joiners as PNG'}).waitFor();assert.equal(await page.getByRole('button',{name:/Hide list/}).count(),0);for(const label of ['New joiners','Offboard queue','In TrainingAcademy, not in the org','Identity review']){const button=page.getByRole('button',{name:`Download ${label} as PNG`,exact:true});if(!await button.count())throw Error('Missing '+label);const dl=page.waitForEvent('download',{timeout:10000});await button.click();const download=await dl;const path=await download.path();assert.ok(fs.statSync(path).size>100);}assert.equal(await page.getByRole('button',{name:/Hide list/}).count(),4)});
 await check('failed acknowledgement stays visible with error',async()=>{await page.getByRole('button',{name:'Ack',exact:true}).click();await page.getByRole('alert').waitFor();assert.match(await page.getByRole('alert').innerText(),/Could not acknowledge/);assert.equal(await page.getByRole('button',{name:'Ack',exact:true}).isEnabled(),true)});
 await check('modal focus initial, containment, iframe Escape, restore',async()=>{const replay=page.getByRole('button',{name:/Take the tour/});await replay.focus();await replay.click();const close=page.getByRole('button',{name:'Close tour',exact:true});await close.waitFor();assert.equal(await close.evaluate(el=>el===document.activeElement),true);for(let i=0;i<12;i++){await page.keyboard.press('Tab');assert.equal(await page.locator('dialog').evaluate(el=>el.contains(document.activeElement)),true)}const frame=page.frames().find(f=>f.url().includes('/TrainingAcademy-tour/'));if(!frame)throw Error('Tour frame absent');await frame.waitForLoadState();await frame.locator('body').click({position:{x:100,y:100}});await page.keyboard.press('Escape');await close.waitFor({state:'detached'});assert.equal(await replay.evaluate(el=>el===document.activeElement),true)});
 await check('Save All catches network error and retains only unsaved row',async()=>{await go('/config');await page.getByRole('spinbutton',{name:'Completion window for Safety A, days'}).waitFor();const primed=await page.evaluate(async clientUrl=>{const api=await import(clientUrl);return api.apiFetchMemo('/v1/TrainingAcademy/summary',60000)},apiClientUrl);assert.equal(primed.headcount_assigned,1);await page.getByRole('spinbutton',{name:'Completion window for Safety A, days'}).fill('31');await page.getByRole('spinbutton',{name:'Completion window for Safety B, days'}).fill('32');await page.locator('#cfgSaveAll').click();await page.getByRole('alert').filter({hasText:/Could not save Safety B/}).waitFor();assert.equal(await page.locator('tr.dirty').count(),1);assert.match(await page.locator('tr.dirty').innerText(),/Safety B/);assert.equal(await page.locator('#cfgSaveAll').isEnabled(),true);await page.getByRole('button',{name:'Save',exact:true}).click();await page.waitForTimeout(100);assert.equal(await page.locator('tr.dirty').count(),1);const refreshed=await page.evaluate(async clientUrl=>{const api=await import(clientUrl);return api.apiFetchMemo('/v1/TrainingAcademy/summary',60000)},apiClientUrl);assert.equal(refreshed.headcount_assigned,2)});
 fs.writeFileSync(process.env.ACADEMY_TEST_RESULTS || '/private/tmp/TrainingAcademy-screen-regressions-results.json',JSON.stringify({results,errors,apiClientUrl,mode:'local Vite; synthetic fixture APIs only; no production access'},null,2));
 await browser.close(); if(results.some(r=>!r.pass)||errors.length)process.exitCode=1;
})().catch(e=>{console.error(e);process.exitCode=1});
