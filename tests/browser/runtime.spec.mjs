import { browserStand, evidenceDirectory, privateStandPath } from './fixtures/run-evidence.mjs';
import { test as base, expect } from '@playwright/test';
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { createHash, randomUUID } from 'node:crypto';
import { completeStartedAssessment } from './fixtures/assessment-completion-profile.mjs';
import { persistReceipt } from './fixtures/receipt-file.mjs';
import { settledAnswerStatus } from './fixtures/answer-status.mjs';
const root=process.cwd(), python=process.env.BROWSER_PYTHON || path.join(root,'.venv/bin/python');
const fixture=JSON.parse(fs.readFileSync('tests/browser/fixtures/v1.json','utf8'));
const executionTitle = 'EXEC-CONTOUR technical profile continues one owned Cycle to an opened Report';
const test=base.extend({context:async({browser},use)=>{
 const context=await browser.newContext({viewport:{width:1440,height:1000},locale:'ru-RU',acceptDownloads:true});
 try{await use(context);}finally{await context.close();}
},stand:async({},use,info)=>{
  if(!process.env.STAND_ADMIN_URL) throw new Error('Explicit isolated STAND_ADMIN_URL required');
  const dedicated = info.title === executionTitle && process.env.P4K_PLATFORM_CHECK_EVIDENCE;
  const dir = dedicated ? evidenceDirectory('runtime', privateStandPath(info, dedicated)) : browserStand(info, 'runtime');
  fs.mkdirSync(dir,{recursive:true});
  const statePath = path.join(dir,'state.json');
  const port = dedicated ? Number(process.env.P4K_PORT) : 18830;
  const reservedRun = dedicated && process.env.P4K_PLATFORM_CHECK_RUN_ID;
  const cli = (action) => {
    const args = ['scripts/test_stand.py', action, '--state', statePath, '--port', String(port), '--gateway', '1'];
    if (action === 'create' && reservedRun) args.push('--run-id', reservedRun);
    const result = spawnSync(python, args, { encoding: 'utf8' });
    fs.appendFileSync(path.join(dir,'prepare.log'), result.stdout + result.stderr);
    if (result.status !== 0) throw new Error(action + ': ' + result.stderr);
  };
  let server;
  cli('create');
  try{
    cli('bootstrap');
    {const inputs=JSON.parse(fs.readFileSync(statePath));inputs.qa_orchestration=true;inputs.browser_scenario='acceptance-v1';fs.writeFileSync(statePath,JSON.stringify(inputs));}
    if(info.title.includes('repeated ASK')){
      const inputs=JSON.parse(fs.readFileSync(statePath));inputs.browser_repeat_ask=true;fs.writeFileSync(statePath,JSON.stringify(inputs));
    }
    if(info.title.includes('without ASK')){
      const inputs=JSON.parse(fs.readFileSync(statePath));inputs.browser_no_ask=true;fs.writeFileSync(statePath,JSON.stringify(inputs));
    }
    if(info.title.includes('without scenario reply')){
      const inputs=JSON.parse(fs.readFileSync(statePath));inputs.browser_silent_turn=true;fs.writeFileSync(statePath,JSON.stringify(inputs));
    }
    if(!info.title.includes('Unapproved LIMITED')){
      const inputs=JSON.parse(fs.readFileSync(statePath));inputs.component_plan_fixture='browser-component-plan-boundary/1';fs.writeFileSync(statePath,JSON.stringify(inputs));
      info.annotations.push({type:'synthetic_upstream',description:'Static component plan-policy fixture only; NOT pilot/human admission. Real AS/start/time checks remain.'});
      info.annotations.push({type:'synthetic_upstream',description:'Legacy acquaintance source fixture without managed assignments; NOT REMAIN04 waiting/assignment proof.'});
    }else{
      // Exercise assessment first-start admission, not the pre-existing QA-only
      // component continuation path (which is not a product admission claim).
      // Preserve only the separately guarded legacy acquaintance source needed
      // to reach that downstream admission check; the plan gate remains real.
      const inputs=JSON.parse(fs.readFileSync(statePath));inputs.qa_orchestration=false;
      inputs.legacy_acquaintance_fixture='browser-legacy-acquaintance-boundary/1';
      fs.writeFileSync(statePath,JSON.stringify(inputs));
      info.annotations.push({type:'synthetic_upstream',description:'Legacy acquaintance source fixture only; plan/start admission is real and not substituted.'});
    }
    if(info.title.includes('character')){const inputs=JSON.parse(fs.readFileSync(statePath));inputs.browser_case='character';fs.writeFileSync(statePath,JSON.stringify(inputs));}
    if((info.title.includes('REV-02') || info.title.includes('P10.5') || info.title.includes('G10.7'))){const inputs=JSON.parse(fs.readFileSync(statePath));inputs.browser_profile='unprepared';fs.writeFileSync(statePath,JSON.stringify(inputs));}
    if(info.title.includes('no admitted catalog')){const inputs=JSON.parse(fs.readFileSync(statePath));inputs.browser_catalog='unavailable';fs.writeFileSync(statePath,JSON.stringify(inputs));}
    cli('seed');
    const variant=info.title.includes('C1')?'budget':info.title.includes('C2')?'deadline':'ordinary';
    const prep=spawnSync(python,['scripts/browser_stand.py','--state',statePath,'--variant',variant],{encoding:'utf8'});
    if(prep.status!==0)throw new Error(prep.stderr);
    const fd=fs.openSync(path.join(dir,'app.log'),'a');
    const inputs=JSON.parse(fs.readFileSync(statePath));
    const fixtureServer=inputs.component_plan_fixture||inputs.legacy_acquaintance_fixture;
    server=spawn(python,fixtureServer?['tests/browser_component_server.py','--state',statePath]:['scripts/test_stand.py','serve','--state',statePath],{stdio:['ignore',fd,fd]});fs.closeSync(fd);
    const url=`http://127.0.0.1:${port}`;
    await expect.poll(async()=>{try{return (await fetch(url+'/health/ready')).status}catch{return 0}},{timeout:30000}).toBe(200);
    const state=JSON.parse(fs.readFileSync(statePath,'utf8'));
    await use({url,state,dir,cli,dedicated});
  }finally{
    if(server && server.exitCode===null){
      const ended=new Promise(resolve=>server.once('exit',resolve));
      server.kill('SIGTERM');
      await Promise.race([ended,new Promise(resolve=>setTimeout(resolve,5000))]);
      if(server.exitCode===null){server.kill('SIGKILL');await ended;}
    }
    if (dedicated && fs.existsSync(path.join(dir, 'start-attempt.json'))
        && !fs.existsSync(path.join(dir, 'completion.json'))) {
      persistReceipt(path.join(dir, 'cleanup-deferred.json'), {
        run_id: reservedRun, reason: 'TERMINAL_EXECUTION_EXPORT_UNVERIFIED', database_preserved: true,
      });
    } else {
      cli('destroy');
    }
    await info.attach('server-log',{path:path.join(dir,'app.log'),contentType:'text/plain'});
  }
}});
test.beforeEach(async({page,stand,browser},info)=>{
 page.acceptanceDir=stand.dir;page.acceptanceNetwork=[];page.acceptanceConsole=[];
 await page.setViewportSize({width:1440,height:1000});
 await info.attach('browser-version',{body:browser.version(),contentType:'text/plain'});
 page.on('console',message=>page.acceptanceConsole.push({type:message.type(),text:message.text()}));
 page.on('pageerror',error=>page.acceptanceConsole.push({type:'pageerror',text:error.stack||error.message}));
 page.on('response',async response=>{
   const url=new URL(response.url());
   if(!url.pathname.startsWith('/users/assessment/') || response.request().method()!=='POST')return;
   try{page.acceptanceNetwork.push({at:new Date().toISOString(),path:url.pathname,status:response.status(),response:await response.json()});}catch{}
 });
});
test.afterEach(async({page},info)=>{
 await info.attach('assessment-http',{body:JSON.stringify(page.acceptanceNetwork||[],null,2),contentType:'application/json'});
 await info.attach('browser-console',{body:JSON.stringify(page.acceptanceConsole||[],null,2),contentType:'application/json'});
});
async function login(page,stand,email='participant@example.test',prepare=false,navigate=true,allowDashboard=false){
 if(!page.acceptanceDialogHandler){page.on('dialog',dialog=>dialog.accept());page.acceptanceDialogHandler=true;}
 page.on('response',async response=>{try{if(response.url().endsWith('/runtime') && response.ok()){page.acceptanceCycle=(await response.json()).cycle_id;}}catch{/* Navigation may discard diagnostic response bodies. */}});
 if(navigate) await page.goto(stand.url);
 await page.locator('#email-input').fill(email);
 await page.locator('#request-magic-link-button').click();
 await page.locator('#magic-token-input').fill(stand.state.password);
 await page.locator('#verify-magic-link-button').click();
 const continueButton=page.getByRole('button',{name:'Продолжить',exact:true}).filter({visible:true});
 const confirm=page.getByRole('button',{name:'Подтвердить профиль',exact:true}).filter({visible:true});
 const onboardingSkip=page.getByRole('button',{name:'Пропустить',exact:true}).filter({visible:true});
 const assessmentAction=page.locator('#assessment-action-button').filter({visible:true});
 const welcomeAction=page.locator('#start-first-assessment').filter({visible:true});
 const dashboard=page.locator('#dashboard-panel').filter({visible:true});
 const completedDashboardAction=page.locator('#processing-panel').getByRole('button',{name:'В личный кабинет',exact:true}).filter({visible:true});
 let routeReady=continueButton.or(confirm).or(onboardingSkip).or(assessmentAction).or(welcomeAction);
 if(allowDashboard)routeReady=routeReady.or(dashboard).or(completedDashboardAction);
 await expect(routeReady.first()).toBeVisible({timeout:15000});
 await page.waitForTimeout(1000);
 if(allowDashboard&&await completedDashboardAction.isVisible()){
   await completedDashboardAction.click();
   await expect(dashboard).toBeVisible();
   return;
 }
 if(await onboardingSkip.isVisible())await onboardingSkip.click();
 routeReady=continueButton.or(confirm).or(assessmentAction).or(welcomeAction);
 if(allowDashboard)routeReady=routeReady.or(dashboard);
 await expect(routeReady.first()).toBeVisible();
 if(await continueButton.isVisible())await continueButton.click();
 if(await assessmentAction.isVisible()||await welcomeAction.isVisible()||(allowDashboard&&await dashboard.isVisible()))return;
 await expect(confirm).toBeVisible();
 await expect(confirm).toBeEnabled();
 if(prepare){
   const options=await (await page.request.get(stand.url+'/users/assessment/profile/options')).json();
   expect(options.current_profile).toBeNull();
   await page.locator('[name="role_profile_version_id"]').selectOption({label:'Менеджер проекта, продукта или процесса · версия 1'});
   await page.locator('[name="assessment_configuration_id"]').selectOption({label:'E10.2 controlled catalog'});
   await page.locator('[name="position"]').fill('Эксперт по программам');
   await page.locator('[name="duties"]').fill('Согласовать план разработки программ');
   await test.info().attach('profile-confirmation',{body:await page.screenshot({fullPage:true}),contentType:'image/png'});
 }
 await confirm.click();
 await expect(page.locator('#assessment-action-button')).toBeVisible();
}
test('Same-domain email outside the exact allowlist is denied',async({page,stand})=>{
 await page.goto(stand.url);
 await page.locator('#email-input').fill('outside@example.test');
 const denied=page.waitForResponse(response=>new URL(response.url()).pathname==='/users/auth/email/request-link');
 await page.locator('#request-magic-link-button').click();
 expect((await denied).status()).toBe(403);
 await expect(page.locator('#auth-email-sent')).toBeVisible();
 await expect(page.locator('#auth-email-sent')).toContainText('Доступ пока не открыт');
 await expect(page.locator('#auth-token-form')).toBeHidden();
});
test('Organization invitation keeps context and cannot admit a member of another organization',async({page,stand})=>{
 const invitation=`browser-invitation-${stand.state.run_id}`;
 await page.goto(`${stand.url}/?invite=${encodeURIComponent(invitation)}`);
 await expect(page.locator('#organization-invitation-context')).toContainText('Синтетическая организация E10.2');
 await expect(page.locator('#organization-invitation-context')).toContainText('Техническое приглашение');
 await page.reload();
 await expect(page.locator('#organization-invitation-context')).toContainText('Синтетическая организация E10.2');
 await page.locator('#email-input').fill('member-b@example.test');
 const denied=page.waitForResponse(response=>new URL(response.url()).pathname==='/users/auth/email/request-link');
 await page.locator('#request-magic-link-button').click();
 expect((await denied).status()).toBe(403);
 await expect(page.locator('#auth-email-sent')).toBeVisible();
 await expect(page.locator('#auth-email-sent')).toContainText('Доступ пока не открыт');
 await expect(page.locator('#auth-token-form')).toBeHidden();
});
async function start(page,expected='готовности'){
 const entrySelector='#dashboard-panel:not(.hidden) #assessment-action-button, #ai-welcome-panel:not(.hidden) #start-first-assessment';
 await expect.poll(()=>page.locator(entrySelector).count()).toBe(1);
 await page.evaluate(selector=>document.querySelector(selector)?.click(),entrySelector);
 await expect.poll(async()=>await page.locator('#onboarding-panel').isVisible() || await page.locator('#prechat-panel').isVisible()).toBe(true);
 if(await page.locator('#onboarding-panel').isVisible()){
  await completeAcquaintance(page);
  if(!await page.locator('#interview-panel').isVisible()){
   await expect.poll(()=>page.locator(entrySelector).count()).toBe(1);
   await page.evaluate(selector=>document.querySelector(selector)?.click(),entrySelector);
  }
 }
 if(await page.locator('#prechat-panel').isVisible())await page.locator('#prechat-start-button').click();
 await expect(page.locator('#interview-textarea')).toBeEnabled({timeout:15000});
 await expect(page.locator('#interview-messages')).toContainText(expected);
 await test.info().attach('interview-start',{body:await page.screenshot({fullPage:true}),contentType:'image/png'});
}
async function completeAcquaintance(page,{expectBlocked=false}={}){
 const panel=page.locator('#onboarding-panel');
 const answers=[
  'Синтетические задачи: анализировать материалы и согласовывать рабочие решения.',
  'Синтетические решения: проверять условия и выбирать обоснованный следующий шаг.',
  'Синтетические ограничения: сроки, зависимости и взаимодействие с коллегами.',
 ];
 let answerIndex=0;
 for(let step=0;step<16 && await panel.isVisible();step+=1){
  if(expectBlocked && await page.locator('#onboarding-title').textContent()==='Старт оценки пока недоступен')return;
  const next=page.locator('#onboarding-next');
  // Preparation/start can finish between loop iterations. A hidden acquaintance
  // panel has no next action; start() still verifies the actual interview below.
  await expect.poll(async()=>!await panel.isVisible() || await next.isEnabled()).toBe(true);
  if(!await panel.isVisible())break;
  const input=panel.locator('.onboarding-answer');
  if(await input.isEnabled())await input.fill(answers[answerIndex++]||`Синтетический ответ ${answerIndex}.`);
  const marker=`${await panel.getAttribute('data-step')}|${await page.locator('#onboarding-title').textContent()}`;
  const startsAssessment=(await next.textContent())==='Приступить к оценке';
  const committedStart=startsAssessment?page.waitForResponse(response=>
   response.request().method()==='POST' && new URL(response.url()).pathname==='/users/assessment/cycles/start',
   {timeout:30000}):null;
  await next.click();
  if(committedStart)expect((await committedStart).ok()).toBeTruthy();
  await expect.poll(async()=>{
   if(!await panel.isVisible())return true;
   return `${await panel.getAttribute('data-step')}|${await page.locator('#onboarding-title').textContent()}`!==marker;
  },{timeout:5000}).toBe(true);
 }
 await expect(panel).toBeHidden();
}
test('Unapproved LIMITED is blocked by the real server and UI without a component substitution',async({page,stand},info)=>{
 await login(page,stand);
 await page.locator('#dashboard-panel:not(.hidden) #assessment-action-button, #ai-welcome-panel:not(.hidden) #start-first-assessment').click();
 await expect(page.locator('#onboarding-panel')).toBeVisible();
 await completeAcquaintance(page,{expectBlocked:true});
 await expect(page.locator('#onboarding-title')).toHaveText('Старт оценки пока недоступен');
 await expect(page.getByRole('button',{name:'Приступить к оценке',exact:true})).toHaveCount(0);
 const uid=await page.evaluate(()=>JSON.parse(localStorage.getItem('agent4k.pendingUser')).id);
 const model=await (await page.request.get(`${stand.url}/users/${uid}/acquaintance`)).json();
 const prepared=model.prepared_plan;
 expect(prepared.plan.status).toBe('LIMITED');
 expect(prepared.start_readiness.can_start).toBe(false);
 expect(prepared.start_readiness.reasons).toContain('PILOT_PLAN_PLANNED_TARGET_GAP');
 const denied=await page.request.post(`${stand.url}/users/assessment/cycles/start`,{
  data:{idempotency_key:randomUUID(),cycle_id:prepared.cycle_id,selected_skills:['K1','K2','K3','K4']}});
 expect(denied.status()).toBe(409);
 expect((await denied.json()).detail).toContain('M7_START_NOT_ADMITTED:PILOT_PLAN_PLANNED_TARGET_GAP');
 const statusResponse=await page.request.get(`${stand.url}/users/assessment/m7/cycles/${prepared.cycle_id}`);
 expect(statusResponse.ok()).toBe(true);
 const status=await statusResponse.json();
 expect(status.collection_status).toBe('prepared');
 expect(status.calendar_deadline).toBeNull();
 await expect(page.locator('#interview-panel')).toBeHidden();
 await info.attach('real-limited-denial',{body:JSON.stringify({start_readiness:prepared.start_readiness,
  http_start_status:denied.status(),response:await denied.json(),cycle_status:status,
  component_substitution:false}),contentType:'application/json'});
});
async function startIndependentCycle(page,stand,expected='готовности'){
 const response=await page.request.post(`${stand.url}/users/assessment/cycles/start`,{
  data:{idempotency_key:randomUUID(),selected_skills:['K1','K2','K3','K4']},
 });
 expect(response.ok()).toBeTruthy();
 const payload=await response.json();
 const cycle=payload.runtime?.cycle_id||payload.plan?.cycle_id;
 expect(cycle).toBeTruthy();page.acceptanceCycle=cycle;
 await page.goto(`${stand.url}/?screen=interview&cycle_id=${encodeURIComponent(cycle)}`);
 await expect(page.locator('#interview-textarea')).toBeEnabled({timeout:15000});
 await expect(page.locator('#interview-messages')).toContainText(expected);
}
const completedCycleCards=(page)=>page.locator('#completed-assessments .participant-assessment-card:has([data-dashboard-action="open_report"])');
async function openCompletedReport(page,expectedCycles,cycleId=null){
 await expect(page.locator('#dashboard-panel')).toBeVisible();
 const completed=completedCycleCards(page);
 await expect(completed).toHaveCount(expectedCycles);
 const cycleIds=await completed.evaluateAll(cards=>cards.map(card=>card.dataset.cycleId));
 expect(cycleIds.every(Boolean)).toBe(true);expect(new Set(cycleIds).size).toBe(expectedCycles);
 const card=cycleId
  ? completed.and(page.locator(`[data-cycle-id="${cycleId}"]`))
  : completed.first();
 await expect(card).toHaveCount(1);
 await card.locator('.participant-assessment-action').click();
 await expect(page.locator('#m8-report-state')).toContainText('Результат готов');
}
async function answer(page,text=fixture.answer){
 const cycle=new URL(page.url()).searchParams.get('cycle_id') || page.acceptanceCycle;
 expect(cycle).toBeTruthy();
 await page.locator('#interview-textarea').fill(text);
 const receipt=page.waitForResponse(response=>response.request().method()==='POST'
  && /^\/users\/assessment\/(m5\/situations\/[^/]+\/turns|m7\/clarifications\/[^/]+\/answers)$/.test(new URL(response.url()).pathname));
 await page.locator('#interview-submit-button').click();
 expect((await receipt).ok()).toBeTruthy();
 await expect.poll(async()=>{
  const response=await page.request.get(`${new URL(page.url()).origin}/users/assessment/cycles/${cycle}/runtime`);
  if(!response.ok())return false;
  const snapshot=await response.json();
  return snapshot.trace?.turns?.some(turn=>turn.speaker_type==='assessee' && turn.content_text===text) || false;
 },{timeout:30000}).toBe(true);
 await expect(settledAnswerStatus(page)).toBeAttached();
 await expect(page.locator('#interview-submit-button')).toHaveText('Отправить');
 await expect(page.locator('#interview-messages .own')).toContainText([text]);
}
async function report(page,stand,info){
 const nextCase=page.getByRole('button',{name:'Приступить к следующей ситуации'});
 try{
  await nextCase.waitFor({state:'visible',timeout:3000});
  const cycle=new URL(page.url()).searchParams.get('cycle_id');
  const closed=await page.request.post(`${stand.url}/users/assessment/m7/cycles/${cycle}/completion`,{
   data:{action:'complete',reason:'browser_fixture_plan_finished',idempotency_key:randomUUID()},
  });
  expect(closed.ok()).toBeTruthy();await page.reload();
 }catch(_error){}
 await expect.poll(async()=>page.evaluate(async()=>{
  const user=JSON.parse(localStorage.getItem('agent4k.pendingUser')||'null');
  if(!user?.id)return 'missing_owner';
  const response=await fetch(`/users/${user.id}/journey-state`,{credentials:'same-origin'});
  if(!response.ok)return `http_${response.status}`;
  return (await response.json()).report_status;
 }),{timeout:70000}).toBe('ready');
 const readyCycle=new URL(page.url()).searchParams.get('cycle_id') || page.acceptanceCycle;
 expect(readyCycle).toBeTruthy();
 await page.goto(`${stand.url}/?screen=processing&cycle_id=${encodeURIComponent(readyCycle)}`);
 const publicationResponse=await page.request.get(`${stand.url}/users/assessment/m8/cycles/${encodeURIComponent(readyCycle)}/reports/latest`);
 expect(publicationResponse.ok()).toBeTruthy();
 const publication=await publicationResponse.json();
 const noSkillResults=Array.isArray(publication.c67.skills)
  && publication.c67.skills.every(skill=>skill.outcome==='no_result');
 await expect(page.locator('#processing-outcome-title')).toHaveText(
  noSkillResults?'Отчёт готов':'Ваш результат готов',{timeout:70000});
 await page.screenshot({path:path.join(stand.dir,'outcome-ready-1440.png'),fullPage:true});
 await page.setViewportSize({width:390,height:844});
 await page.screenshot({path:path.join(stand.dir,'outcome-ready-390.png'),fullPage:true});
 expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
 for (const width of [320,720]) {
  await page.setViewportSize({width,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
 }
 await page.setViewportSize({width:1440,height:1000});
 await page.getByRole('button',{name:'Посмотреть результат'}).click();
 await expect(page.locator('#report-panel')).toBeVisible();
 await expect(page.locator('#m8-report-state')).toContainText('Результат готов',{timeout:70000});
 await expect(page.locator('#m8-report-title')).toHaveText('Ваши результаты');
 await expect(page.locator('#m8-report-tabs [role="tab"]')).toHaveCount(5);
 await expect(page.locator('#m8-report-tabs [role="tab"]').first()).toHaveText('Общий обзор');
 const cycle=new URL(page.url()).searchParams.get('cycle_id');expect(cycle).toBeTruthy();
 const response=await page.request.get(`${stand.url}/users/assessment/m8/cycles/${cycle}/reports/latest`);expect(response.ok()).toBeTruthy();const saved=await response.json();
 const hasNumericScores=saved.c67.skills.some(skill=>skill.score?.value!=null);
 if(hasNumericScores){
  await expect(page.locator('#m8-report-chart svg')).toBeVisible();
  await page.getByRole('button',{name:'Шкалы'}).click();
  await expect(page.locator('#m8-report-chart .m8-score-bars')).toBeVisible();
  await page.getByRole('button',{name:'Заливка'}).click();
 }else await expect(page.locator('#m8-report-chart .m8-chart-empty')).toContainText('Числовых показателей нет');
 await expect(page.locator('#m8-report-limitations li').filter({hasText:'Числовой показатель не определяет общий уровень владения навыком'})).toHaveCount(1);
 await expect(page.locator('#m8-report-detail')).not.toContainText('общий уровень навыка не присваивается');
 await expect(page.locator('#m8-report-shell')).not.toContainText(/Indicator:|IA:|Turn:|Fragment:/);
 const downloadPromise=page.waitForEvent('download');await page.locator('#report-download-button').click();
 const download=await downloadPromise;const pdf=path.join(stand.dir,'report.pdf');await download.saveAs(pdf);
 expect(fs.readFileSync(pdf).subarray(0,4).toString()).toBe('%PDF');
 await info.attach('report-pdf',{path:pdf,contentType:'application/pdf'});
 fs.writeFileSync(path.join(stand.dir,'report.json'),JSON.stringify(saved,null,2));
 await info.attach('report',{path:path.join(stand.dir,'report.json'),contentType:'application/json'});
 const checked=spawnSync(python,['scripts/verify_browser_pdf.py',pdf,path.join(stand.dir,'report.json')],{encoding:'utf8'});
 expect(checked.status,checked.stderr).toBe(0);
 await info.attach('pdf-content-check',{body:checked.stdout,contentType:'text/plain'});
 await page.screenshot({path:path.join(stand.dir,'report.png'),fullPage:true});
 await info.attach('report-ui',{path:path.join(stand.dir,'report.png'),contentType:'image/png'});
 await page.reload();await expect(page.locator('#m8-report-state')).toContainText('Результат готов');
 expect(await (await page.request.get(`${stand.url}/users/assessment/m8/cycles/${cycle}/reports/latest`)).json()).toEqual(saved);
 return saved;
}
test('S10-A and T11-10 positive, clarification and saved Report/PDF',async({page,stand},info)=>{
 // Deliberately hold the real committed start response beyond the old helper's
 // five-second title deadline. No fake start result or extra Cycle is created.
 let firstStart=true;
 await page.route('**/users/assessment/cycles/start',async route=>{
  if(!firstStart)return route.continue();
  firstStart=false;
  const response=await route.fetch();
  await new Promise(resolve=>setTimeout(resolve,6000));
  await route.fulfill({response});
 });
 await login(page,stand);await start(page);await answer(page);
 const dialogue=await runtime(page,stand);
 const delivered=dialogue.trace.events.find(x=>x.event_type==='mandatory_update');
 expect(delivered).toBeTruthy();expect(delivered.sequence_no).toBeGreaterThan(dialogue.trace.turns[0].sequence_no);
 expect(JSON.stringify(dialogue)).not.toContain('execution_envelope');
 const scenarioEnd=page.waitForResponse(response=>response.request().method()==='POST' && new URL(response.url()).pathname.endsWith('/transitions'));
 await page.locator('#interview-finish-button').click();
 expect((await scenarioEnd).ok()).toBeTruthy();
 stand.cli('drain');
 await expect(page.locator('#interview-messages')).toContainText(fixture.question,{timeout:30000});
 await info.attach('clarification-ui',{body:await page.screenshot({fullPage:true}),contentType:'image/png'});
 await answer(page,fixture.clarification_answer);
 await expect(page.locator('#interview-finish-button')).toBeEnabled({timeout:30000});
 const situationFinish=page.waitForResponse(response=>response.request().method()==='POST' && new URL(response.url()).pathname.endsWith('/finish-situation'));
 await page.locator('#interview-finish-button').click();
 expect((await situationFinish).ok()).toBeTruthy();
 const outcomeCycle=new URL(page.url()).searchParams.get('cycle_id') || page.acceptanceCycle;
 const closed=await page.request.post(`${stand.url}/users/assessment/m7/cycles/${outcomeCycle}/completion`,{
  data:{action:'complete',reason:'browser_fixture_plan_finished',idempotency_key:randomUUID()},
 });
 expect(closed.ok()).toBeTruthy();
 const detailPattern='**/users/assessment/m8/cycles/*/status';
 await page.route(detailPattern,route=>route.fulfill({json:{collection_status:'collection_closed',
  results_status:'processing',report_status:'not_created',route_progress:{completed:1,total:2}}}));
 await page.goto(`${stand.url}/?screen=processing&cycle_id=${encodeURIComponent(outcomeCycle)}`);
 await expect(page.locator('#processing-outcome-title')).toHaveText('Спасибо за ваши ответы');
 await expect(page.locator('#processing-outcome-notice')).toBeHidden();
 await page.screenshot({path:path.join(stand.dir,'outcome-waiting-1440.png'),fullPage:true});
 await page.setViewportSize({width:390,height:844});
 await page.screenshot({path:path.join(stand.dir,'outcome-waiting-390.png'),fullPage:true});
 await page.setViewportSize({width:1440,height:1000});
 await page.unroute(detailPattern);
 await page.route(detailPattern,route=>route.fulfill({json:{collection_status:'collection_closed',
  results_status:'failed',report_status:'not_created',processing:{status:'failed',allowed_actions:[]}}}));
 await page.reload();
 await expect(page.locator('#processing-outcome-title')).toHaveText('Произошла ошибка обработки. Подробности пока недоступны');
 await page.screenshot({path:path.join(stand.dir,'outcome-failed-1440.png'),fullPage:true});
 await page.setViewportSize({width:390,height:844});
 await page.screenshot({path:path.join(stand.dir,'outcome-failed-390.png'),fullPage:true});
 await page.unroute(detailPattern);
 await page.route(detailPattern,route=>route.abort());
 await page.locator('#processing-panel').getByRole('button',{name:'Проверить состояние',exact:true}).click();
 await expect(page.locator('#processing-outcome-notice')).toContainText('Не удалось обновить состояние');
 await page.screenshot({path:path.join(stand.dir,'outcome-offline-390.png'),fullPage:true});
 await page.setViewportSize({width:1440,height:1000});
 await page.screenshot({path:path.join(stand.dir,'outcome-offline-1440.png'),fullPage:true});
 await page.unroute(detailPattern);
 stand.cli('drain');
 const saved=await report(page,stand,info);
 const resultResponse=await page.request.get(`${stand.url}/users/assessment/m8/cycles/${saved.cycle_id}/results`);
 expect(resultResponse.ok()).toBeTruthy();const results=await resultResponse.json();
 await info.attach('saved-results',{body:JSON.stringify(results,null,2),contentType:'application/json'});
 const mixed=results.results.observations.filter(x=>['K1.I16','K1.I17'].includes(x.indicator_id));
 expect(mixed.map(x=>x.outcome)).toEqual(['INSUFFICIENT_EVIDENCE','L1']);
 const scored=saved.c67.skills.filter(x=>x.score?.value!=null);
 expect(scored.map(x=>x.skill_id)).toEqual(['K1.3','K1.4']);
 for(const skill of scored){expect(skill.outcome).toBe('partial_score');expect(skill.score).toEqual({value:1,numerator:1,denominator:1});expect(skill.skill_level).toBeUndefined();}
 expect(saved.c67.coverage.full_m2.admissible_contributions.numerator).toBe(2);
 expect(saved.c67.coverage.full_m2.admissible_contributions.denominator).toBe(61);
 expect(saved.c67.recommendations).toBeUndefined();
 expect(['ready','failed']).toContain(saved.c67.descriptive.status);
 expect(saved.c67.descriptive.input).toBeUndefined();
 expect(saved.c67.cycle_id).toBe(saved.cycle_id);
 expect(saved.c67.results_revision_id).toBe(saved.results_revision_id);
 const other=await page.context().browser().newContext();const second=await other.newPage();await login(second,stand,'other@example.test',false,true,true);
 for(const endpoint of [`/users/assessment/m8/cycles/${saved.cycle_id}/results`,`/users/assessment/m8/cycles/${saved.cycle_id}/reports/latest`,`/users/assessment/m8/reports/${saved.id}/pdf`])expect((await second.request.get(stand.url+endpoint)).status()).toBe(403);
 await other.close();
 // N3/N4: rare saved-history/failure fixtures only after the full positive browser path.
 for(const kind of ['legacy','failure']){
   const prep=spawnSync(python,['scripts/browser_report_fixture.py','--state',path.join(stand.dir,'state.json'),'--cycle',saved.cycle_id,'--kind',kind],{encoding:'utf8'});
   expect(prep.status,prep.stderr).toBe(0);
   await page.reload();
   const dir=path.join(stand.dir,kind);fs.mkdirSync(dir);
   const rare=await report(page,{...stand,dir},info);
   expect(rare.results_revision_id).toBe(saved.results_revision_id);expect(rare.c67.recommendations).toBeUndefined();
   expect(rare.c67.skills).toEqual(saved.c67.skills);
   if(kind==='failure')expect(rare.c67.descriptive.status).toBe('failed');
   await expect(page.locator('#report-panel')).not.toContainText('Недопустимое историческое проявление');
   const url=`${stand.url}/users/assessment/m8/cycles/${saved.cycle_id}/reports/regenerate`,data={idempotency_key:'browser-regenerate-'+kind};
   const blocked=await page.request.post(url,{data});expect(blocked.status()).toBe(404);
   expect((await (await page.request.get(`${stand.url}/users/assessment/m8/reports/${rare.id}`)).json()).id).toBe(rare.id);
 }

});

test(executionTitle,async({page,stand},info)=>{
 test.setTimeout(240000);
 const runId = stand.state.run_id;
 await login(page,stand);
 if (stand.dedicated) persistReceipt(path.join(stand.dir, 'start-attempt.json'), { run_id: runId });
 await start(page);
 const first=await runtime(page,stand);
 const cycleId=first.cycle_id;
 const initialSituationId=first.current_situation.assessment_situation_id;
 const code = {
   sha: spawnSync('git', ['rev-parse', 'HEAD'], { encoding: 'utf8' }).stdout.trim(),
   branch: spawnSync('git', ['rev-parse', '--abbrev-ref', 'HEAD'], { encoding: 'utf8' }).stdout.trim(),
   files: Object.fromEntries(['tests/assessment_completion_evidence.py', 'tests/assessment_execution_export.py']
     .map(file => [file, createHash('sha256').update(fs.readFileSync(file)).digest('hex')])),
 };
 const answerCount = first.trace.turns.filter(turn => turn.speaker_type === 'assessee').length;
 expect(answerCount).toBe(0);
 const firstHash = persistReceipt(path.join(stand.dir, 'first-case-receipt.json'), {
   run_id: runId, cycle: { cycle_id: cycleId }, assessment_situation: { assessment_situation_id: initialSituationId },
   assessment_answers: answerCount,
 });
 const firstLink = { file: 'first-case-receipt.json', sha256: firstHash };
 persistReceipt(path.join(stand.dir, 'run.json'), {
   run_id: runId, database: stand.state.database, profile: 'assessment-execution-contour/2',
   provider_transport: 'controlled_fixture', started_at: new Date().toISOString(), code,
   first_case_receipt: { ...firstLink, cycle_id: cycleId },
 });
 let receipt;
 try {
   receipt = await completeStartedAssessment({
     page,base:stand.url,cycleId,runId,evidenceDir:stand.dir,
     initialSituationId,advanceWorkers:async()=>stand.cli('drain'),
     onStage: (stages) => persistReceipt(path.join(stand.dir, 'execution-progress.json'), { run_id: runId, stages }),
   });
 } catch (error) {
   const reason = /^(RUN_DEADLINE_EXCEEDED|RUN_NO_PROGRESS_EXCEEDED|DRIVER_RUN_STEP_LIMIT|DRIVER_AS_STEP_LIMIT)$/
     .test(error.message) ? error.message : 'RUN_FAILED';
   persistReceipt(path.join(stand.dir, 'driver-stop.json'), { run_id: runId, reason });
   throw error;
 }
 expect(receipt.contract).toBe('assessment-execution-contour/2');
 expect(receipt.cycle_id).toBe(cycleId);
 expect(receipt.initial_assessment_situation_id).toBe(initialSituationId);
 expect(receipt.situation_count).toBeGreaterThan(0);
 expect(receipt.report_opened).toBe(true);
 expect(receipt.stages.at(-1).stage).toBe('report_opened');
 receipt.first_case_receipt = { ...firstLink, assessment_answers: answerCount };
 const file = 'execution-contour-receipt.json';
 const digest = persistReceipt(path.join(stand.dir, file), receipt);
 persistReceipt(path.join(stand.dir, 'completion.json'), {
   run_id: runId, status: 'completed', exit_code: 0, receipt_file: file, receipt_sha256: digest,
 });
 await info.attach('execution-contour-receipt',{
   body:JSON.stringify(receipt,null,2),contentType:'application/json',
 });
});
test('F08 committed Finish with lost response recovers through reload without a second transition',async({page,stand})=>{
 test.setTimeout(240000);
 await login(page,stand);await start(page);await answer(page);
 const first=await runtime(page,stand);
 const situationId=first.current_situation.assessment_situation_id;
 let transitionPosts=0;
 await page.route(`**/users/assessment/m5/situations/${situationId}/transitions`,async route=>{
   transitionPosts+=1;
   const committed=await route.fetch();
   expect(committed.status()).toBe(200);
   await route.abort('failed');
 });
 await page.locator('#interview-finish-button').click();
 await expect(page.locator('#interview-error')).toContainText('Итог команды неизвестен');
 await expect(page.locator('#interview-submit-button')).toBeDisabled();
 await expect(page.locator('#interview-finish-button')).toBeDisabled();
 expect(transitionPosts).toBe(1);
 await page.unroute(`**/users/assessment/m5/situations/${situationId}/transitions`);
 stand.cli('drain');
 await page.reload();
 const receipt=await completeStartedAssessment({
   page,base:stand.url,cycleId:first.cycle_id,runId:stand.state.run_id,evidenceDir:stand.dir,
   initialSituationId:situationId,advanceWorkers:async()=>stand.cli('drain'),
 });
 expect(receipt.report_opened).toBe(true);
 expect(transitionPosts).toBe(1);
});
test('F08 late Finish receipt cannot restore a closed AS or restart the timer',async({page,context,stand})=>{
 test.setTimeout(120000);
 await login(page,stand);await start(page);await answer(page);
 const first=await runtime(page,stand);
 const firstSituationId=first.current_situation.assessment_situation_id;
 const transitionPath=`**/users/assessment/m5/situations/${firstSituationId}/transitions`;
 let releaseReceipt;
 const receiptGate=new Promise(resolve=>{releaseReceipt=resolve;});
 let markCommitted;
 const committed=new Promise(resolve=>{markCommitted=resolve;});
 let posts=0;
 await page.route(transitionPath,async route=>{
   posts+=1;
   const receipt=await route.fetch();
   expect(receipt.status()).toBe(200);
   markCommitted();
   await receiptGate;
   try{await route.fulfill({response:receipt});}catch{/* The AS may have advanced. */}
 });
 let second;
 try{
   await page.locator('#interview-finish-button').click();
   await Promise.race([committed,new Promise((_,reject)=>setTimeout(
     ()=>reject(new Error('FINISH_NOT_COMMITTED_WITHIN_15_SECONDS')),15000))]);
   stand.cli('drain');
   second=await context.newPage();second.on('dialog',dialog=>dialog.accept());
   await second.goto(`${stand.url}/?screen=interview&cycle_id=${encodeURIComponent(first.cycle_id)}`);
   await expect(second.locator('#interview-messages')).toContainText(fixture.question,{timeout:30000});
   await answer(second,fixture.clarification_answer);
   const finish=second.waitForResponse(response=>response.request().method()==='POST'
     && new URL(response.url()).pathname.endsWith('/finish-situation'));
   await second.locator('#interview-finish-button').click();
   expect((await finish).ok()).toBe(true);
   stand.cli('drain');
   const next=second.waitForResponse(response=>response.request().method()==='POST'
     && new URL(response.url()).pathname.endsWith('/present-next'));
   await second.getByRole('button',{name:'Приступить к следующей ситуации'}).click();
   expect((await next).ok()).toBe(true);
   const after=await runtime(second,stand);
   const secondSituationId=after.current_situation.assessment_situation_id;
   expect(secondSituationId).not.toBe(firstSituationId);
   const remaining=async()=>page.locator('#interview-timer-badge').textContent();
   const beforeTimer=await remaining();
   // Finish stops polling while its response is pending. The late receipt must
   // read the server's current AS and render position 2 before we inspect storage.
   releaseReceipt();
   await expect(page.locator('#interview-case-badge')).toContainText('Ситуация 2 из', {timeout:15000});
   await page.waitForTimeout(500);
   expect(await page.evaluate(()=>localStorage.getItem('agent4k.productAssessmentSituationId')))
     .toBe(secondSituationId);
   const afterTimer=await remaining();
   const seconds=value=>{const match=String(value).match(/(\d{2}):(\d{2})/);return match?Number(match[1])*60+Number(match[2]):null;};
   expect(seconds(beforeTimer)).not.toBeNull();
   expect(seconds(afterTimer)).not.toBeNull();
   expect(seconds(afterTimer)).toBeLessThanOrEqual(seconds(beforeTimer)+1);
   expect(posts).toBe(1);
   await page.unroute(transitionPath);
   await page.reload();
   expect((await runtime(page,stand)).current_situation.assessment_situation_id).toBe(secondSituationId);
   await second.close();second=null;
   const receipt=await completeStartedAssessment({
     page,base:stand.url,cycleId:first.cycle_id,runId:stand.state.run_id,evidenceDir:stand.dir,
     initialSituationId:secondSituationId,advanceWorkers:async()=>stand.cli('drain'),
   });
   expect(receipt.report_opened).toBe(true);
 }finally{
   releaseReceipt();
   if(!page.isClosed())try{await page.unroute(transitionPath);}catch{/* Browser may close on timeout. */}
   if(second&&!second.isClosed())try{await second.close();}catch{/* Browser may close on timeout. */}
 }
});
test('F08 committed Finish with stalled headers reaches a bounded unknown state',async({page,stand})=>{
 test.setTimeout(240000);
 await login(page,stand);await start(page);await answer(page);
 const first=await runtime(page,stand);
 const situationId=first.current_situation.assessment_situation_id;
 const transitionPath=`**/users/assessment/m5/situations/${situationId}/transitions`;
 let transitionPosts=0;
 let releaseHeaders;
 const heldHeaders=new Promise(resolve=>{releaseHeaders=resolve;});
 await page.route(transitionPath,async route=>{
   transitionPosts+=1;
   const committed=await route.fetch();
   expect(committed.status()).toBe(200);
   await heldHeaders;
   try{await route.fulfill({response:committed});}catch{/* The client deadline aborted this request. */}
 });
 try{
   const startedAt=Date.now();
   await page.locator('#interview-finish-button').click();
   await expect(page.locator('#interview-error')).toContainText('Итог команды неизвестен',{timeout:40000});
   expect(Date.now()-startedAt).toBeLessThan(40000);
   await expect(page.locator('#interview-submit-button')).toBeDisabled();
   await expect(page.locator('#interview-finish-button')).toBeDisabled();
   expect(transitionPosts).toBe(1);
 }finally{
   releaseHeaders();
   await page.unroute(transitionPath);
 }
 stand.cli('drain');
 await page.reload();
 const receipt=await completeStartedAssessment({
   page,base:stand.url,cycleId:first.cycle_id,runId:stand.state.run_id,evidenceDir:stand.dir,
   initialSituationId:situationId,advanceWorkers:async()=>stand.cli('drain'),
 });
 expect(receipt.report_opened).toBe(true);
 expect(transitionPosts).toBe(1);
});
test('F08 committed Finish with stalled body reaches a bounded unknown state',async({page,stand})=>{
 test.setTimeout(240000);
 await login(page,stand);await start(page);await answer(page);
 const first=await runtime(page,stand);
 const situationId=first.current_situation.assessment_situation_id;
 await page.evaluate((target)=>{
   const originalFetch=window.fetch.bind(window);
   window.__f08BodyStallCount=0;
   window.fetch=async (...args)=>{
     const response=await originalFetch(...args);
     if(String(args[0]).includes(target) && args[1]?.method==='POST'){
       window.__f08BodyStallCount+=1;
       const stream=new ReadableStream({start(controller){
         controller.enqueue(new TextEncoder().encode('{'));
       }});
       return new Response(stream,{status:response.status,headers:response.headers});
     }
     return response;
   };
 },`/users/assessment/m5/situations/${situationId}/transitions`);
 const startedAt=Date.now();
 await page.locator('#interview-finish-button').click();
 await expect(page.locator('#interview-error')).toContainText('Итог команды неизвестен',{timeout:40000});
 expect(Date.now()-startedAt).toBeLessThan(40000);
 expect(await page.evaluate(()=>window.__f08BodyStallCount)).toBe(1);
 await expect(page.locator('#interview-submit-button')).toBeDisabled();
 stand.cli('drain');
 await page.reload();
 const receipt=await completeStartedAssessment({
   page,base:stand.url,cycleId:first.cycle_id,runId:stand.state.run_id,evidenceDir:stand.dir,
   initialSituationId:situationId,advanceWorkers:async()=>stand.cli('drain'),
 });
 expect(receipt.report_opened).toBe(true);
});
test('F08 known Finish refusal remains distinct from an unknown outcome',async({page,stand})=>{
 test.setTimeout(240000);
 await login(page,stand);await start(page);await answer(page);
 const first=await runtime(page,stand);
 const situationId=first.current_situation.assessment_situation_id;
 const transitionPath=`**/users/assessment/m5/situations/${situationId}/transitions`;
 let refusedPosts=0;
 await page.route(transitionPath,route=>{
   refusedPosts+=1;
   return route.fulfill({status:409,contentType:'application/json',
     body:JSON.stringify({detail:'M5_STATE_REVISION_CONFLICT'})});
 });
 await page.locator('#interview-finish-button').click();
 await expect(page.locator('#interview-error')).toContainText('Сервер отклонил завершение сценария');
 await expect(page.locator('#interview-error')).not.toContainText('Итог команды неизвестен');
 expect(refusedPosts).toBe(1);
 const server=await (await page.request.get(`${stand.url}/users/assessment/cycles/${first.cycle_id}/runtime`)).json();
 expect(server.current_situation.status).toBe('active');
 await page.unroute(transitionPath);
 await page.reload();
 const receipt=await completeStartedAssessment({
   page,base:stand.url,cycleId:first.cycle_id,runId:stand.state.run_id,evidenceDir:stand.dir,
   initialSituationId:situationId,advanceWorkers:async()=>stand.cli('drain'),
 });
 expect(receipt.report_opened).toBe(true);
 expect(refusedPosts).toBe(1);
});
test('F08 Finish without ASK closes the AS and waits for explicit Next',async({page,stand})=>{
 test.setTimeout(240000);
 await login(page,stand);await start(page);await answer(page);
 const first=await runtime(page,stand);
 const firstSituationId=first.current_situation.assessment_situation_id;
 const end=page.waitForResponse(response=>response.request().method()==='POST'
   && new URL(response.url()).pathname.endsWith('/transitions'));
 await page.locator('#interview-finish-button').click();
 expect((await end).ok()).toBe(true);
 stand.cli('drain');
 const nextButton=page.getByRole('button',{name:'Приступить к следующей ситуации'});
 await expect(nextButton).toBeVisible({timeout:30000});
 await expect(page.locator('#interview-textarea')).toBeDisabled();
 const between=await runtime(page,stand);
 expect(between.between_situations).toBeTruthy();
 expect(between.current_situation).toBeNull();
 expect(between.clarification?.status).not.toBe('ASK');
 const selected=page.waitForResponse(response=>response.request().method()==='POST'
   && new URL(response.url()).pathname.endsWith('/present-next'));
 await nextButton.click();
 expect((await selected).status()).toBe(201);
 const second=await runtime(page,stand);
 expect(second.current_situation.assessment_situation_id).not.toBe(firstSituationId);
 const receipt=await completeStartedAssessment({
   page,base:stand.url,cycleId:first.cycle_id,runId:stand.state.run_id,evidenceDir:stand.dir,
   initialSituationId:second.current_situation.assessment_situation_id,
   advanceWorkers:async()=>stand.cli('drain'),
 });
 expect(receipt.report_opened).toBe(true);
});
test('F07 known 409 from a closed AS preserves the draft and releases its old answer slot',async({page,stand})=>{
 test.setTimeout(240000);
 await login(page,stand);await start(page);await answer(page);
 const first=await runtime(page,stand);
 const situationId=first.current_situation.assessment_situation_id;
 const runtimePath=`**/users/assessment/cycles/${first.cycle_id}/runtime`;
 await page.route(runtimePath,route=>route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(first)}));
 const closed=await page.request.post(`${stand.url}/users/assessment/m5/situations/${situationId}/transitions`,{
   data:{action:'scenario_end',reason:'synthetic_other_tab',request_id:randomUUID()},
 });
 expect(closed.status()).toBe(200);
 const rejectedText='Синтетический ответ после закрытия ситуации не должен стать Turn.';
 await page.locator('#interview-textarea').fill(rejectedText);
 const rejected=page.waitForResponse(response=>response.request().method()==='POST'
   && new URL(response.url()).pathname.endsWith(`/situations/${situationId}/turns`));
 await page.locator('#interview-submit-button').click();
 expect((await rejected).status()).toBe(409);
 await expect(page.locator('#interview-error')).toContainText('Ошибка отправки. Текст сохранён в поле.');
 await expect(page.locator('#interview-textarea')).toHaveValue(rejectedText);
 await expect(page.locator('.interview-message-delivery-status:visible')).toHaveCount(0);
 const server=await (await page.request.get(`${stand.url}/users/assessment/cycles/${first.cycle_id}/runtime`)).json();
 expect(server.trace.turns.filter(turn=>turn.content_text===rejectedText)).toHaveLength(0);
 await page.unroute(runtimePath);
 stand.cli('drain');
 await page.reload();
 await expect(page.getByRole('button',{name:'Повторить отправку',exact:true})).toHaveCount(0);
 await expect(page.getByRole('button',{name:'Мои оценки',exact:true})).toBeEnabled();
 const receipt=await completeStartedAssessment({
   page,base:stand.url,cycleId:first.cycle_id,runId:stand.state.run_id,evidenceDir:stand.dir,
   initialSituationId:situationId,advanceWorkers:async()=>stand.cli('drain'),
 });
 expect(receipt.report_opened).toBe(true);
});
test('F07 fresh 403 is explained without persisting the refused Turn',async({page,stand})=>{
 test.setTimeout(240000);
 await login(page,stand);await start(page);
 const first=await runtime(page,stand);
 const situationId=first.current_situation.assessment_situation_id;
 const rejectedText='Синтетический ответ F07 с определённым отказом 403.';
 const turnPath=`**/users/assessment/m5/situations/${situationId}/turns`;
 let refusedPosts=0;
 await page.route(turnPath,route=>{
   refusedPosts+=1;
   return route.fulfill({status:403,contentType:'application/json',
     body:JSON.stringify({detail:'M5_FORBIDDEN_SITUATION'})});
 });
 await page.locator('#interview-textarea').fill(rejectedText);
 await page.locator('#interview-submit-button').click();
 await expect(page.locator('#interview-error')).toContainText('Ошибка отправки. Текст сохранён в поле.');
 await expect(page.locator('#interview-textarea')).toHaveValue(rejectedText);
 await expect(page.locator('#interview-submit-button')).toBeDisabled();
 expect(refusedPosts).toBe(1);
 const server=await (await page.request.get(`${stand.url}/users/assessment/cycles/${first.cycle_id}/runtime`)).json();
 expect(server.trace.turns.filter(turn=>turn.content_text===rejectedText)).toHaveLength(0);
 await page.unroute(turnPath);
 await page.getByRole('button',{name:'Повторить отправку',exact:true}).click();
 await expect.poll(async()=> (await runtime(page,stand)).trace.turns
   .filter(turn=>turn.content_text===rejectedText).length).toBe(1);
 const receipt=await completeStartedAssessment({
   page,base:stand.url,cycleId:first.cycle_id,runId:stand.state.run_id,evidenceDir:stand.dir,
   initialSituationId:situationId,advanceWorkers:async()=>stand.cli('drain'),
 });
 expect(receipt.report_opened).toBe(true);
 expect(refusedPosts).toBe(1);
});
test('F07 saved Turn without scenario reply does not invent a message',async({page,stand})=>{
 test.setTimeout(240000);
 await login(page,stand);await start(page);
 const first=await runtime(page,stand);
 const situationId=first.current_situation.assessment_situation_id;
 const answerText='Синтетический ответ без обязательной реплики сценария.';
 await answer(page,answerText);
 const after=await runtime(page,stand);
 expect(after.current_situation.assessment_situation_id).toBe(situationId);
 expect(after.trace.turns.filter(turn=>turn.speaker_type==='assessee' && turn.content_text===answerText)).toHaveLength(1);
 expect(after.trace.events.filter(event=>['mandatory_update','character_response'].includes(event.event_type))).toHaveLength(0);
 await expect(page.locator('#interview-messages .own')).toContainText([answerText]);
 const receipt=await completeStartedAssessment({
   page,base:stand.url,cycleId:first.cycle_id,runId:stand.state.run_id,evidenceDir:stand.dir,
   initialSituationId:situationId,advanceWorkers:async()=>stand.cli('drain'),
 });
 expect(receipt.report_opened).toBe(true);
});
test('F07 old runtime poll cannot replace the saved Turn after readback',async({page,stand})=>{
 test.setTimeout(240000);
 await login(page,stand);await start(page);
 const first=await runtime(page,stand);
 const situationId=first.current_situation.assessment_situation_id;
 const runtimePath=`**/users/assessment/cycles/${first.cycle_id}/runtime`;
 let releaseStale;
 const staleGate=new Promise(resolve=>{releaseStale=resolve;});
 let captureStale;
 const captured=new Promise(resolve=>{captureStale=resolve;});
 let confirmDelivery;
 const delivered=new Promise(resolve=>{confirmDelivery=resolve;});
 let heldPolls=0;
 let routeRemoved=false;
 await page.route(runtimePath,async route=>{
   if(route.request().method()!=='GET' || heldPolls>0)return route.continue();
   heldPolls+=1;
   const stale=await route.fetch();
   expect(stale.status()).toBe(200);
   captureStale();
   await staleGate;
   try{await route.fulfill({response:stale});}catch{/* Navigation may cancel the old poll. */}
   confirmDelivery();
 });
 try{
   await Promise.race([captured,new Promise((_,reject)=>setTimeout(
     ()=>reject(new Error('POLL_NOT_CAPTURED_WITHIN_15_SECONDS')),15000))]);
   const answerText='Синтетический Turn для проверки позднего poll.';
   await answer(page,answerText);
   const saved=await runtime(page,stand);
   expect(saved.trace.turns.filter(turn=>turn.content_text===answerText)).toHaveLength(1);
   await expect(page.locator('#interview-messages .own')).toContainText([answerText]);
   releaseStale();
   await delivered;
   await page.waitForTimeout(500);
   await expect(page.locator('#interview-messages .own')).toContainText([answerText]);
   await expect(page.locator('#interview-finish-button')).toBeEnabled();
   await page.unroute(runtimePath);
   routeRemoved=true;
   await page.reload();
   await expect(page.locator('#interview-messages .own')).toContainText([answerText]);
   const receipt=await completeStartedAssessment({
     page,base:stand.url,cycleId:first.cycle_id,runId:stand.state.run_id,evidenceDir:stand.dir,
     initialSituationId:situationId,advanceWorkers:async()=>stand.cli('drain'),
   });
   expect(receipt.report_opened).toBe(true);
 }finally{
   releaseStale();
   if(!routeRemoved&&!page.isClosed())await page.unroute(runtimePath);
 }
 expect(heldPolls).toBe(1);
});
test('F07 late Turn receipt cannot redraw an AS advanced in another tab',async({page,context,stand})=>{
 test.setTimeout(120000);
 await login(page,stand);await start(page);
 const first=await runtime(page,stand);
 const firstSituationId=first.current_situation.assessment_situation_id;
 const answerText='Синтетический Turn с поздним ответом после смены AS.';
 const turnPath=`**/users/assessment/m5/situations/${firstSituationId}/turns`;
 let releaseReceipt;
 const receiptGate=new Promise(resolve=>{releaseReceipt=resolve;});
 let markCommitted;
 const committed=new Promise(resolve=>{markCommitted=resolve;});
 let posts=0;
 await page.route(turnPath,async route=>{
   posts+=1;
   const receipt=await route.fetch();
   expect(receipt.status()).toBe(200);
   markCommitted();
   await receiptGate;
   try{await route.fulfill({response:receipt});}catch{/* The page may have left the AS. */}
 });
 let second;
 try{
   await page.locator('#interview-textarea').fill(answerText);
   await page.locator('#interview-submit-button').click();
   await Promise.race([committed,new Promise((_,reject)=>setTimeout(
     ()=>reject(new Error('TURN_NOT_COMMITTED_WITHIN_15_SECONDS')),15000))]);
   stand.cli('drain');
   second=await context.newPage();
   second.on('dialog',dialog=>dialog.accept());
   await second.goto(`${stand.url}/?screen=interview&cycle_id=${encodeURIComponent(first.cycle_id)}`);
   await expect(second.locator('#interview-messages .own')).toContainText([answerText]);
   const end=second.waitForResponse(response=>response.request().method()==='POST'
     && new URL(response.url()).pathname.endsWith('/transitions'));
   await expect(second.locator('#interview-finish-button')).toBeEnabled({timeout:15000});
   await second.locator('#interview-finish-button').click({timeout:15000});
   expect((await end).ok()).toBe(true);
   stand.cli('drain');
   await expect(second.locator('#interview-messages')).toContainText(fixture.question,{timeout:30000});
   await answer(second,fixture.clarification_answer);
   const finish=second.waitForResponse(response=>response.request().method()==='POST'
     && new URL(response.url()).pathname.endsWith('/finish-situation'));
   await second.locator('#interview-finish-button').click();
   expect((await finish).ok()).toBe(true);
   stand.cli('drain');
   const next=second.waitForResponse(response=>response.request().method()==='POST'
     && new URL(response.url()).pathname.endsWith('/present-next'));
   await second.getByRole('button',{name:'Приступить к следующей ситуации'}).click();
   expect((await next).ok()).toBe(true);
   const after=await runtime(second,stand);
   const secondSituationId=after.current_situation.assessment_situation_id;
   expect(secondSituationId).not.toBe(firstSituationId);
   // The other tab can write this shared storage key before this page renders
   // the new AS. Synchronize on this page's visible position before late receipt.
   await expect(page.locator('#interview-case-badge')).toContainText('Ситуация 2 из', {timeout:15000});
   releaseReceipt();
   await page.waitForTimeout(500);
   expect(await page.evaluate(()=>localStorage.getItem('agent4k.productAssessmentSituationId')))
     .toBe(secondSituationId);
   expect(posts).toBe(1);
   await page.unroute(turnPath);
   await page.reload();
   const current=await runtime(page,stand);
   expect(current.current_situation.assessment_situation_id).toBe(secondSituationId);
   expect(current.trace.turns.filter(turn=>turn.content_text===answerText)).toHaveLength(0);
   await second.close();second=null;
   const receipt=await completeStartedAssessment({
     page,base:stand.url,cycleId:first.cycle_id,runId:stand.state.run_id,evidenceDir:stand.dir,
     initialSituationId:secondSituationId,advanceWorkers:async()=>stand.cli('drain'),
   });
   expect(receipt.report_opened).toBe(true);
 }finally{
   releaseReceipt();
   if(!page.isClosed())try{await page.unroute(turnPath);}catch{/* Browser may close on timeout. */}
   if(second&&!second.isClosed())try{await second.close();}catch{/* Browser may close on timeout. */}
 }
});
test('F07 committed Turn with stalled body stays pending until exact readback',async({page,stand})=>{
 test.setTimeout(240000);
 await login(page,stand);await start(page);
 const first=await runtime(page,stand);
 const situationId=first.current_situation.assessment_situation_id;
 const answerText='Синтетический ответ F07 с задержанным телом подтверждения.';
 await page.evaluate((target)=>{
   const originalFetch=window.fetch.bind(window);
   window.__f07BodyStallCount=0;
   window.fetch=async (...args)=>{
     const response=await originalFetch(...args);
     if(String(args[0]).includes(target) && args[1]?.method==='POST'){
       window.__f07BodyStallCount+=1;
       const stream=new ReadableStream({start(controller){
         controller.enqueue(new TextEncoder().encode('{'));
       }});
       return new Response(stream,{status:response.status,headers:response.headers});
     }
     return response;
   };
 },`/users/assessment/m5/situations/${situationId}/turns`);
 await page.locator('#interview-textarea').fill(answerText);
 const startedAt=Date.now();
 await page.locator('#interview-submit-button').click();
 await expect.poll(async()=>page.evaluate(()=>window.__f07BodyStallCount)).toBe(1);
 await expect(page.locator('#interview-error'))
   .toContainText(/Отправка не подтверждена|Ответ сохранён/,{timeout:40000});
 expect(Date.now()-startedAt).toBeLessThan(40000);
 expect(await page.evaluate(()=>window.__f07BodyStallCount)).toBe(1);
 await expect(page.locator('#interview-submit-button')).toBeDisabled();
 await page.reload();
 await expect(page.locator('#interview-messages .own')).toContainText([answerText]);
 const restored=await runtime(page,stand);
 expect(restored.trace.turns.filter(turn=>turn.content_text===answerText)).toHaveLength(1);
 const receipt=await completeStartedAssessment({
   page,base:stand.url,cycleId:first.cycle_id,runId:stand.state.run_id,evidenceDir:stand.dir,
   initialSituationId:situationId,advanceWorkers:async()=>stand.cli('drain'),
 });
 expect(receipt.report_opened).toBe(true);
});
test('F09 lost presentation response reads the same opened AS without duplicate preparation',async({page,stand})=>{
 test.setTimeout(240000);
 await login(page,stand);await start(page);await answer(page);
 const first=await runtime(page,stand);
 const firstSituationId=first.current_situation.assessment_situation_id;
 const scenarioEnd=page.waitForResponse(response=>response.request().method()==='POST'
   && new URL(response.url()).pathname.endsWith('/transitions'));
 await page.locator('#interview-finish-button').click();
 expect((await scenarioEnd).ok()).toBe(true);
 stand.cli('drain');
 await expect(page.locator('#interview-messages')).toContainText(fixture.question,{timeout:30000});
 await answer(page,fixture.clarification_answer);
 await expect(page.locator('#interview-finish-button')).toBeEnabled({timeout:30000});
 const finish=page.waitForResponse(response=>response.request().method()==='POST'
   && new URL(response.url()).pathname.endsWith('/finish-situation'));
 await page.locator('#interview-finish-button').click();
 expect((await finish).ok()).toBe(true);
 stand.cli('drain');
 const nextButton=page.getByRole('button',{name:'Приступить к следующей ситуации'});
 await nextButton.waitFor({state:'visible'});
 let nextPosts=0;
 const nextPattern=`**/users/assessment/m7/cycles/${first.cycle_id}/present-next`;
 await page.route(nextPattern,async route=>{
   nextPosts+=1;
   const committed=await route.fetch();
   expect(committed.status()).toBe(201);
   await route.abort('failed');
 });
 const ready=await runtime(page,stand);
 expect(ready.current_situation).toBeNull();
 expect(ready.next_presentation.assessment_situation_id).not.toBe(firstSituationId);
 await nextButton.click();
 await expect(page.locator('#interview-textarea')).toBeEnabled();
 expect(nextPosts).toBe(1);
 await page.unroute(nextPattern);
 await page.reload();
 const second=await runtime(page,stand);
 expect(second.cycle_id).toBe(first.cycle_id);
 expect(second.current_situation.assessment_situation_id).not.toBe(firstSituationId);
 await expect(page.locator('#interview-textarea')).toBeEnabled();
 const receipt=await completeStartedAssessment({
   page,base:stand.url,cycleId:first.cycle_id,runId:stand.state.run_id,evidenceDir:stand.dir,
   initialSituationId:second.current_situation.assessment_situation_id,
   advanceWorkers:async()=>stand.cli('drain'),
 });
 expect(receipt.report_opened).toBe(true);
 expect(nextPosts).toBe(1);
});
test('F09 committed presentation with stalled headers recovers through the saved runtime',async({page,stand})=>{
 test.setTimeout(240000);
 await login(page,stand);await start(page);await answer(page);
 const first=await runtime(page,stand);
 const firstSituationId=first.current_situation.assessment_situation_id;
 const scenarioEnd=page.waitForResponse(response=>response.request().method()==='POST'
   && new URL(response.url()).pathname.endsWith('/transitions'));
 await page.locator('#interview-finish-button').click();
 expect((await scenarioEnd).ok()).toBe(true);
 stand.cli('drain');
 await expect(page.locator('#interview-messages')).toContainText(fixture.question,{timeout:30000});
 await answer(page,fixture.clarification_answer);
 await expect(page.locator('#interview-finish-button')).toBeEnabled({timeout:30000});
 const finish=page.waitForResponse(response=>response.request().method()==='POST'
   && new URL(response.url()).pathname.endsWith('/finish-situation'));
 await page.locator('#interview-finish-button').click();
 expect((await finish).ok()).toBe(true);
 stand.cli('drain');
 const nextButton=page.getByRole('button',{name:'Приступить к следующей ситуации'});
 await nextButton.waitFor({state:'visible'});
 const nextPattern=`**/users/assessment/m7/cycles/${first.cycle_id}/present-next`;
 let nextPosts=0;
 let releaseHeaders;
 const heldHeaders=new Promise(resolve=>{releaseHeaders=resolve;});
 await page.route(nextPattern,async route=>{
   nextPosts+=1;
   const committed=await route.fetch();
   expect(committed.status()).toBe(201);
   await heldHeaders;
   try{await route.fulfill({response:committed});}catch{/* Client deadline aborted. */}
 });
 try{
   const startedAt=Date.now();
   await nextButton.click();
   await expect(page.locator('#interview-textarea')).toBeEnabled({timeout:40000});
   expect(Date.now()-startedAt).toBeLessThan(40000);
   expect(nextPosts).toBe(1);
 }finally{
   releaseHeaders();
   await page.unroute(nextPattern);
 }
 await page.reload();
 const second=await runtime(page,stand);
 expect(second.cycle_id).toBe(first.cycle_id);
 expect(second.current_situation.assessment_situation_id).not.toBe(firstSituationId);
 const receipt=await completeStartedAssessment({
   page,base:stand.url,cycleId:first.cycle_id,runId:stand.state.run_id,evidenceDir:stand.dir,
   initialSituationId:second.current_situation.assessment_situation_id,
   advanceWorkers:async()=>stand.cli('drain'),
 });
 expect(receipt.report_opened).toBe(true);
 expect(nextPosts).toBe(1);
});
test('F09 two tabs converge on one next AS without duplicate preparation',async({page,context,stand})=>{
 test.setTimeout(240000);
 await login(page,stand);await start(page);await answer(page);
 const first=await runtime(page,stand);
 const firstSituationId=first.current_situation.assessment_situation_id;
 const end=page.waitForResponse(response=>response.request().method()==='POST'
   && new URL(response.url()).pathname.endsWith('/transitions'));
 await page.locator('#interview-finish-button').click();
 expect((await end).ok()).toBe(true);
 stand.cli('drain');
 await expect(page.locator('#interview-messages')).toContainText(fixture.question,{timeout:30000});
 await answer(page,fixture.clarification_answer);
 const finish=page.waitForResponse(response=>response.request().method()==='POST'
   && new URL(response.url()).pathname.endsWith('/finish-situation'));
 await page.locator('#interview-finish-button').click();
 expect((await finish).ok()).toBe(true);
 stand.cli('drain');
 const firstNext=page.getByRole('button',{name:'Приступить к следующей ситуации'});
 await expect(firstNext).toBeVisible();
 const second=await context.newPage();
 await second.goto(`${stand.url}/?screen=interview&cycle_id=${encodeURIComponent(first.cycle_id)}`);
 const secondNext=second.getByRole('button',{name:'Приступить к следующей ситуации'});
 await expect(secondNext).toBeVisible();
 const between=await runtime(page,stand);
 expect(between.between_situations).toBe(true);
 const runtimePath=`**/users/assessment/cycles/${first.cycle_id}/runtime`;
 const nextPath=`**/users/assessment/m7/cycles/${first.cycle_id}/present-next`;
 let releaseFirst;
 const firstGate=new Promise(resolve=>{releaseFirst=resolve;});
 let committedFirst;
 const firstCommitted=new Promise(resolve=>{committedFirst=resolve;});
 let firstPosts=0,secondPosts=0;
 let advancedSituationId;
 await second.route(runtimePath,route=>route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(between)}));
 await page.route(nextPath,async route=>{
   firstPosts+=1;
   const committed=await route.fetch();
   expect(committed.status()).toBe(201);
   committedFirst();
   await firstGate;
   try{await route.fulfill({response:committed});}catch{/* The tab may reload. */}
 });
 await second.route(nextPath,async route=>{
   secondPosts+=1;
   return route.continue();
 });
 try{
   await firstNext.click();
   await firstCommitted;
   const secondResponse=second.waitForResponse(response=>response.request().method()==='POST'
     && new URL(response.url()).pathname.endsWith('/present-next'));
   await secondNext.click();
   expect((await secondResponse).status()).toBe(201);
   expect(firstPosts).toBe(1);
   expect(secondPosts).toBe(1);
   const advanced=await runtime(second,stand);
   advancedSituationId=advanced.current_situation.assessment_situation_id;
   expect(advancedSituationId).not.toBe(firstSituationId);
   await page.locator('#interview-profile-button').click();
   await expect(page.locator('#dashboard-panel')).toBeVisible();
 }finally{
   releaseFirst();
   await page.waitForTimeout(500);
   if(advancedSituationId){
     await expect(page.locator('#dashboard-panel')).toBeVisible();
     await expect(page.locator('#interview-panel')).toBeHidden();
   }
   await page.unroute(nextPath);
   await second.unroute(nextPath);
   await second.unroute(runtimePath);
 }
 await page.goto(`${stand.url}/?screen=interview&cycle_id=${encodeURIComponent(first.cycle_id)}`);
 await second.reload();
 const pageRuntime=await runtime(page,stand);
 const secondRuntime=await runtime(second,stand);
 const nextSituationId=pageRuntime.current_situation.assessment_situation_id;
 expect(nextSituationId).not.toBe(firstSituationId);
 expect(secondRuntime.current_situation.assessment_situation_id).toBe(nextSituationId);
 const receipt=await completeStartedAssessment({
   page,base:stand.url,cycleId:first.cycle_id,runId:stand.state.run_id,evidenceDir:stand.dir,
   initialSituationId:nextSituationId,advanceWorkers:async()=>stand.cli('drain'),
 });
 expect(receipt.report_opened).toBe(true);
 const exported=JSON.parse(fs.readFileSync(path.join(stand.dir,'terminal-execution-export.json'),'utf8'));
 expect(exported.situations).toHaveLength(2);
 await second.close();
});
test('EXEC-CONTOUR repeated ASK remains in one AS before Report',async({page,stand})=>{
 test.setTimeout(240000);
 await login(page,stand);await start(page);
 const first=await runtime(page,stand);
 const receipt=await completeStartedAssessment({
   page,base:stand.url,cycleId:first.cycle_id,runId:stand.state.run_id,evidenceDir:stand.dir,
   initialSituationId:first.current_situation.assessment_situation_id,
   advanceWorkers:async()=>stand.cli('drain'),
 });
 expect(receipt.report_opened).toBe(true);
 expect(receipt.stages[1].clarified).toBe(true);
 expect(receipt.stages[1].interim_handoffs).toBeGreaterThanOrEqual(2);
});
test('EXEC-CONTOUR C2 calendar closes while analysis is pending',async({page,stand})=>{
 test.setTimeout(240000);
 await login(page,stand);await start(page);
 const first=await runtime(page,stand);
 expect(first.current_situation.status).toBe('active');
 let delayed=false;
 const receipt=await completeStartedAssessment({
   page,base:stand.url,cycleId:first.cycle_id,runId:stand.state.run_id,evidenceDir:stand.dir,
   initialSituationId:first.current_situation.assessment_situation_id,
   advanceWorkers:async()=>{
     if(!delayed){delayed=true;await page.waitForTimeout(35000);}
     stand.cli('drain');
   },
 });
 expect(receipt.report_opened).toBe(true);
 expect(receipt.stages.find((stage)=>stage.stage==='collection_closed').close_reason).toBe('calendar_deadline');
 expect(page.acceptanceNetwork.filter((item)=>item.path.endsWith('/transitions'))).toHaveLength(0);
 expect(page.acceptanceNetwork.filter((item)=>item.path.endsWith('/finish-situation'))).toHaveLength(0);
});
test('EXEC-CONTOUR scenario end from another tab needs no duplicate transition',async({page,context,stand})=>{
 test.setTimeout(120000);
 await login(page,stand);await start(page);
 const first=await runtime(page,stand);
 const other=await context.newPage();
 other.on('dialog',(dialog)=>dialog.accept());
 await other.goto(page.url());
 await expect(other.locator('#interview-textarea')).toBeEnabled();
 await expect(other.locator('#interview-finish-button')).toBeHidden();
 let ended=false;
 const receipt=await completeStartedAssessment({
   page,base:stand.url,cycleId:first.cycle_id,runId:stand.state.run_id,evidenceDir:stand.dir,
   initialSituationId:first.current_situation.assessment_situation_id,
   advanceWorkers:async()=>{
     if(!ended){
       ended=true;
       await other.reload();
       await expect(other.locator('#interview-finish-button')).toBeEnabled();
       const response=other.waitForResponse((item)=>item.request().method()==='POST'
         && new URL(item.url()).pathname.endsWith('/transitions'));
       await other.locator('#interview-finish-button').click();
       expect((await response).ok()).toBe(true);
       // The original tab must observe the transition made in the other tab
       // before the shared completion helper decides whether to finish this AS.
       await page.reload();
     }
     stand.cli('drain');
   },
 });
 expect(receipt.report_opened).toBe(true);
 expect(page.acceptanceNetwork.filter((item)=>item.path.endsWith(`/situations/${first.current_situation.assessment_situation_id}/transitions`))).toHaveLength(0);
 await other.close();
});
async function runtime(page,stand){
 const cycle=new URL(page.url()).searchParams.get('cycle_id') || page.acceptanceCycle;
 // cycle_id is also published by the start response; read-only lookup is not progression.
 if(cycle)return (await page.request.get(`${stand.url}/users/assessment/cycles/${cycle}/runtime`)).json();
 const response=await page.waitForResponse(r=>r.url().endsWith('/runtime'));
 return response.json();
}
async function seedSavedCompletion(stand,cycleId,action,info){
 const prepared=spawnSync(python,['scripts/browser_completion_fixture.py',
   '--state',path.join(stand.dir,'state.json'),'--cycle',cycleId,'--action',action],{encoding:'utf8'});
 expect(prepared.status,prepared.stderr).toBe(0);
 await info.attach('historical-completion-fixture',{body:prepared.stdout,contentType:'application/json'});
}
test('S10-B saved interruption recovery preserves Cycle and deadline',async({page,stand},info)=>{
 await login(page,stand);await start(page);await answer(page);
 const first=await runtime(page,stand);
 await expect(page.locator('#interview-additional-button')).toBeHidden();
 // The public command is refused; seed historical state through the owned stand fixture.
 info.annotations.push({type:'historical_state',description:'Synthetic saved interrupted Cycle; ordinary UI interrupt must remain absent.'});
 const interrupted=await page.request.post(`${stand.url}/users/assessment/m7/cycles/${first.cycle_id}/completion`,{
   data:{action:'interrupt_for_continuation',reason:'synthetic_historical_interruption',idempotency_key:randomUUID()},
 });
 expect(interrupted.status()).toBe(409);
 expect((await interrupted.json()).detail).toBe('M7_PARTICIPANT_MANUAL_CONTROL_NOT_ALLOWED');
 await seedSavedCompletion(stand,first.cycle_id,'interrupt_for_continuation',info);
 await page.reload();
 await expect(page.locator('#interview-case-status')).toContainText('Прохождение прервано');
 await expect(page.locator('#interview-additional-button')).toHaveText('Продолжить сохранённое прохождение');
 await page.locator('#interview-additional-button').click();
 await expect(page.locator('#interview-textarea')).toBeEnabled();
 const second=await runtime(page,stand);
 expect(second.cycle_id).toBe(first.cycle_id);
 expect(second.status.calendar_deadline).toBe(first.status.calendar_deadline);
 expect(second.status.remaining_seconds).toBeLessThanOrEqual(first.status.remaining_seconds);
 expect(second.current_situation.assessment_situation_id).not.toBe(first.current_situation.assessment_situation_id);
 expect(second.trace.turns).toHaveLength(0);
 await answer(page,'Синтетический ответ второй ситуации: уточняю условия и предлагаю согласовать следующий шаг.');
 await page.locator('#interview-finish-button').click();
 await expect(page.locator('#interview-messages')).toContainText(fixture.question,{timeout:30000});
 await answer(page,'Уточняю смысл своего предыдущего ответа: сначала проверить условия передачи.');
 await expect(page.locator('#interview-finish-button')).toBeEnabled({timeout:30000});await page.locator('#interview-finish-button').click();
 const saved=await report(page,stand,info);expect(saved.c67.sessions).toHaveLength(2);
 expect(saved.c67.sessions.every(x=>x.session_id===undefined && x.started_at && x.ended_at)).toBe(true);
 const denied=await page.request.post(`${stand.url}/users/assessment/m7/cycles/${first.cycle_id}/additional-sessions`,{data:{intent_id:second.continuation.intent_id,idempotency_key:'after-close'}});
 expect(denied.status()).toBe(409);
 const newCycle=await page.request.post(stand.url+'/users/assessment/cycles/start',{data:{idempotency_key:randomUUID(),selected_skills:['K1','K2','K3','K4']}});
 expect(newCycle.ok()).toBeTruthy();expect((await newCycle.json()).runtime.cycle_id).not.toBe(first.cycle_id);
 expect((await (await page.request.get(`${stand.url}/users/assessment/m8/cycles/${first.cycle_id}/reports/latest`)).json()).id).toBe(saved.id);
});
for(const variant of ['C1','C2']) test(`S10-${variant} background time closure without another Turn`,async({page,context,stand},info)=>{
 test.setTimeout(240000);
 await login(page,stand);await start(page);await answer(page);
 const before=await runtime(page,stand);
 await info.attach('runtime-before-expiry',{body:JSON.stringify(before,null,2),contentType:'application/json'});
 if(variant==='C2'){
   await expect(page.locator('#interview-pause-button')).toBeHidden();
   // Existing saved pause is a server fixture; UI no longer creates new pauses.
   const paused=await page.request.post(`${stand.url}/users/assessment/m7/cycles/${before.cycle_id}/control`,{
     data:{action:'pause',reason:'synthetic_historical_pause',idempotency_key:randomUUID()},
   });
   expect(paused.status()).toBe(409);
   expect((await paused.json()).detail).toBe('M7_PARTICIPANT_MANUAL_CONTROL_NOT_ALLOWED');
   await seedSavedCompletion(stand,before.cycle_id,'pause',info);
   await page.reload();
   await expect(page.locator('#interview-pause-button')).toHaveText('Продолжить оценку');
   await page.close();page=await context.newPage();
 }else{
   page.acceptanceCdp=await context.newCDPSession(page);
   await page.acceptanceCdp.send('Page.setWebLifecycleState',{state:'frozen'});
   await info.attach('background-visibility',{body:JSON.stringify({at:new Date().toISOString(),lifecycle:'frozen'}),contentType:'application/json'});
 }
 const statusUrl=`${stand.url}/users/assessment/m7/cycles/${before.cycle_id}`;
 // The isolated stand uses a 2s expiry sweep; retain room for the result pipeline on CI.
 await expect.poll(async()=>{const r=await context.request.get(statusUrl);return (await r.json()).collection_status;},{timeout:120000,intervals:[500,1000]}).toBe('calculated');
 await info.attach('runtime-after-expiry',{body:JSON.stringify(await (await context.request.get(statusUrl)).json(),null,2),contentType:'application/json'});
 const late=await context.request.post(`${stand.url}/users/assessment/m5/situations/${before.current_situation.assessment_situation_id}/turns`,{data:{request_id:'late',turn_id:randomUUID(),content:'Late synthetic answer'}});expect(late.status()).toBe(409);
 await info.attach('late-turn',{body:JSON.stringify({status:late.status(),response:await late.json()}),contentType:'application/json'});
 if(variant==='C1'){
   await page.acceptanceCdp.send('Page.setWebLifecycleState',{state:'active'});
   await page.acceptanceCdp.detach();
 }
 await page.bringToFront();
 await page.goto(`${stand.url}/?screen=report&cycle_id=${before.cycle_id}`);
 const saved=await report(page,stand,info);
 expect(saved.c67.collection.reason).toBe(variant==='C1'?'time_budget':'calendar_deadline');
 const trace=await (await page.request.get(`${stand.url}/users/assessment/m5/situations/${before.current_situation.assessment_situation_id}/trace`)).json();
 expect(trace.turns.filter(x=>x.speaker_type==='assessee')).toHaveLength(1);
});
test('Recovery: lost response, unaccepted request, two tabs and owner boundaries',async({page,context,stand})=>{
 await login(page,stand);await start(page);
 const initial=await runtime(page,stand);
 expect(JSON.stringify(initial)).not.toContain('execution_envelope');
 for(const [index,accepted] of [true,false].entries()){
   const seen=[];let first=true;
   await page.route('**/users/assessment/m5/situations/*/turns',async route=>{
     seen.push(route.request().postDataJSON());
     if(first){first=false;if(accepted)await route.fetch();await route.abort('failed');}
     else await route.continue();
   });
   await page.locator('#interview-textarea').fill(fixture.answer);
   await page.locator('#interview-submit-button').click();
   if(accepted){
    // The committed Turn is recovered by receipt readback; it must not be POSTed again.
    await expect.poll(async()=>{
     const snapshot=await runtime(page,stand);
     return snapshot.trace.turns.filter(turn=>turn.speaker_type==='assessee' && turn.content_text===fixture.answer).length;
    }).toBe(index+1);
   }else{
    await expect(page.locator('#interview-error')).toBeVisible();
    await expect(page.locator('#interview-submit-button')).toBeDisabled();
    const status=page.locator('#interview-error');
    const checking=page.waitForResponse(response=>response.request().method()==='GET'
      && new URL(response.url()).pathname.endsWith('/answer-status'));
    await status.getByRole('button',{name:'Проверить отправку',exact:true}).click();
    const checked=new URL((await checking).url());
    expect(checked.searchParams.get('turn_id')).toBe(seen[0].turn_id);
    expect(checked.searchParams.get('request_id')).toBe(seen[0].request_id);
    const retry=status.getByRole('button',{name:'Повторить отправку',exact:true});
    await expect(retry).toBeVisible();
    expect(seen).toHaveLength(1);
    await retry.click();
   }
   await expect(settledAnswerStatus(page)).toBeAttached();
   await expect(page.locator('#interview-submit-button')).toHaveText('Отправить');
   await expect(page.locator('#interview-submit-button')).toBeEnabled();
   await expect.poll(async()=>{
    const snapshot=await runtime(page,stand);
    return snapshot.trace.turns.filter(turn=>turn.speaker_type==='assessee' && turn.content_text===fixture.answer).length;
   }).toBe(index+1);
   expect(seen).toHaveLength(accepted?1:2);
   if(!accepted)expect(seen[1]).toEqual(seen[0]);
   await page.unroute('**/users/assessment/m5/situations/*/turns');
 }
 const saved=await runtime(page,stand);expect(saved.trace.turns.filter(x=>x.speaker_type==='assessee')).toHaveLength(2);
 const tab=await context.newPage();await tab.goto(page.url());
 await expect(tab.locator('#interview-messages .own')).toHaveCount(2);
 await page.reload();await expect(page.locator('#interview-messages .own')).toHaveCount(2);
 const startAgain=await context.request.post(stand.url+'/users/assessment/cycles/start',{data:{idempotency_key:randomUUID(),selected_skills:['K1','K2','K3','K4']}});
 expect((await startAgain.json()).runtime.cycle_id).toBe(initial.cycle_id);
 await page.getByRole('button',{name:'Выйти',exact:true}).click();
 await page.getByRole('dialog', { name: 'Выйти из кабинета?' }).getByRole('button', { name: 'Выйти' }).click();
 await expect(page.locator('#email-input')).toBeVisible();
 await login(page,stand,'other@example.test');
 for(const endpoint of [`/users/assessment/cycles/${initial.cycle_id}/runtime`,`/users/assessment/m5/situations/${initial.current_situation.assessment_situation_id}/trace`])expect((await page.request.get(stand.url+endpoint)).status()).toBe(403);
 await expect(page.locator('#interview-messages')).not.toBeVisible();
});
test('Late 401 in another tab must not revoke a newly authenticated owner',async({page,context,stand})=>{
 await login(page,stand);await start(page);
 const tab=await context.newPage();await tab.goto(page.url());
 await expect(tab.locator('#interview-textarea')).toBeEnabled();
 let captured,fetchExpired,releaseExpired;
 const capturedRequest=new Promise(resolve=>{captured=resolve;});
 const fetchGate=new Promise(resolve=>{fetchExpired=resolve;});
 const deliveryGate=new Promise(resolve=>{releaseExpired=resolve;});
 let expired;
 const expiredResponse=new Promise(resolve=>{expired=resolve;});
 await tab.route('**/users/assessment/cycles/*/runtime',async route=>{
   captured();await fetchGate;
   const response=await route.fetch();
   expired(response.status());await deliveryGate;
   await route.fulfill({response});
 });
 try{
   await capturedRequest;
   await page.getByRole('button',{name:'Выйти',exact:true}).click();
 await page.getByRole('dialog', { name: 'Выйти из кабинета?' }).getByRole('button', { name: 'Выйти' }).click();
   await expect(page.locator('#email-input')).toBeVisible();
   fetchExpired();expect(await expiredResponse).toBe(401);
   await login(page,stand,'other@example.test');
   let backgroundLogouts=0;
   tab.on('request',request=>{if(new URL(request.url()).pathname==='/users/session/logout')backgroundLogouts++;});
   releaseExpired();
   await expect(tab.locator('#email-input')).toBeVisible();
   // Synchronize with completion of the stale response recovery, including any logout.
   await tab.waitForLoadState('networkidle');
   expect(backgroundLogouts).toBe(0);
   const restored=await (await page.request.get(stand.url+'/users/session/restore')).json();
   expect(restored.authenticated).toBe(true);
   expect(restored.user.email).toBe('other@example.test');
 }finally{fetchExpired();releaseExpired();await tab.close();}
});
test('S10-A character branch: actual character Turn, order and no invented recommendation',async({page,stand},info)=>{
 await login(page,stand);await start(page,'Нина');
 const before=await runtime(page,stand);
 expect(before.trace.turns).toHaveLength(0);
 expect(before.plan.plan.catalog.some(x=>x.case_id==='CASE-BROWSER-CHARACTER-01')).toBe(true);
 expect(JSON.stringify(before)).not.toContain(fixture.character_response);
 await answer(page,fixture.character_answer);
 await expect(page.locator('#interview-messages')).toContainText(fixture.character_response);
 const after=await runtime(page,stand);
 const own=after.trace.turns.find(x=>x.speaker_type==='assessee'),character=after.trace.turns.find(x=>x.speaker_type==='character');
 expect(character.speaker_name).toBe('Нина, новый сотрудник');
 const characterBubble=page.locator(`[data-turn-id="${character.turn_id}"] .interview-bubble`);
 await expect(characterBubble).toHaveAttribute('data-speaker-label',character.speaker_name);
 expect(await characterBubble.evaluate(el=>getComputedStyle(el,'::before').content)).toContain(character.speaker_name);
 expect(character.content_text).toBe(fixture.character_response);expect(character.sequence_no).toBeGreaterThan(own.sequence_no);
 const scenarioEnd=page.waitForResponse(response=>response.request().method()==='POST' && new URL(response.url()).pathname.endsWith('/transitions'));
 await page.locator('#interview-finish-button').click();
 expect((await scenarioEnd).ok()).toBeTruthy();
 stand.cli('drain');
 await expect(page.locator('#interview-messages')).toContainText(fixture.character_question,{timeout:30000});
 await info.attach('character-and-clarification-ui',{body:await page.screenshot({fullPage:true}),contentType:'image/png'});
 await answer(page,fixture.character_clarification_answer);
 await expect(page.locator('#interview-finish-button')).toBeEnabled();
 const situationFinish=page.waitForResponse(response=>response.request().method()==='POST' && new URL(response.url()).pathname.endsWith('/finish-situation'));
 await page.locator('#interview-finish-button').click();
 expect((await situationFinish).ok()).toBeTruthy();
 stand.cli('drain');
 const saved=await report(page,stand,info);expect(saved.c67.recommendations).toBeUndefined();
 expect(['ready','failed']).toContain(saved.c67.descriptive.status);
});


test('REV-02 fresh M4 confirmation, canonical context and saved history after login', async({page,stand},info)=>{
 test.setTimeout(240000);
 await login(page,stand,'participant@example.test',true);
 await start(page);await answer(page);
 await page.locator('#interview-finish-button').click();
 await expect(page.locator('#interview-messages')).toContainText(fixture.question,{timeout:30000});
 await answer(page,fixture.clarification_answer);
 await page.locator('#interview-finish-button').click();
 const saved=await report(page,stand,info);
 const results=await (await page.request.get(`${stand.url}/users/assessment/m8/cycles/${saved.cycle_id}/results`)).json();
 expect(results.results.personalized_profile_snapshot.content.user_context.position_or_status).toBe('Эксперт по программам');
 expect(saved.c67.recommendations).toBeUndefined();
 expect(saved.c67.descriptive.input).toBeUndefined();
 const profile=results.results.personalized_profile_snapshot.content;
 expect(profile.user_context.regular_tasks).toBeTruthy();
 expect(profile.organization_context.activity_description).toBe('Техническая проверка');
 await info.attach('canonical-results',{body:JSON.stringify(results,null,2),contentType:'application/json'});
 const regenerated=await page.request.post(`${stand.url}/users/assessment/m8/cycles/${saved.cycle_id}/reports/regenerate`,{data:{idempotency_key:'review-history-revision'}});
 expect(regenerated.status()).toBe(404);const latest=saved;
 // Ordinary logout, then a new login and the dashboard history entry.
 await page.locator('#report-back-button').click();
 await page.locator('#dashboard-panel .user-chip').click();
 await page.locator('#dashboard-restart-button').click();
 await page.getByRole('dialog', { name: 'Выйти из кабинета?' }).getByRole('button', { name: 'Выйти' }).click();
 await expect(page.locator('#email-input')).toBeVisible();
 await login(page,stand,'participant@example.test',false,true,true);
 await openCompletedReport(page,1,saved.cycle_id);
 await info.attach('history-list',{body:await page.screenshot({fullPage:true}),contentType:'image/png'});
 await expect(page.locator('#report-download-button')).toHaveAttribute('data-m8-report-id',latest.id);
 const exact=await (await page.request.get(`${stand.url}/users/assessment/m8/reports/${saved.id}`)).json();expect(exact).toEqual(saved);
 expect(await (await page.request.get(`${stand.url}/users/assessment/m8/reports/${latest.id}`)).json()).toEqual(latest);
 const downloaded=page.waitForEvent('download');await page.locator('#report-download-button').click();
 const pdf=path.join(stand.dir,'history.pdf');await (await downloaded).saveAs(pdf);
 const latestReportPath=path.join(stand.dir,'history-report.json');
 fs.writeFileSync(latestReportPath,JSON.stringify(latest,null,2));
 const historyCheck=spawnSync(python,['scripts/verify_browser_pdf.py',pdf,latestReportPath],{encoding:'utf8'});
 expect(historyCheck.status,historyCheck.stderr).toBe(0);
 await info.attach('history-pdf-check',{body:historyCheck.stdout,contentType:'text/plain'});
 await info.attach('history-pdf',{path:pdf,contentType:'application/pdf'});
 await info.attach('history-report',{body:await page.screenshot({fullPage:true}),contentType:'image/png'});
 // H10.6: a new independent Cycle remains a separate card, revisions stay inside the first.
 await page.locator('#report-back-button').click();
 await startIndependentCycle(page,stand); await answer(page);
 await page.locator('#interview-finish-button').click();
 await expect(page.locator('#interview-messages')).toContainText(fixture.question,{timeout:30000});
 await answer(page,fixture.clarification_answer);
 await page.locator('#interview-finish-button').click();
 const secondDir=path.join(stand.dir,'second-cycle'); fs.mkdirSync(secondDir);
 const second=await report(page,{...stand,dir:secondDir},info);
 expect(second.cycle_id).not.toBe(saved.cycle_id); expect(second.results_revision_id).not.toBe(saved.results_revision_id);
 await page.locator('#report-back-button').click();
 await expect(completedCycleCards(page)).toHaveCount(2);
 await info.attach('two-cycles-and-legacy',{body:await page.screenshot({fullPage:true}),contentType:'image/png'});
 await openCompletedReport(page,2,saved.cycle_id);
 await expect(page.locator('#report-download-button')).toHaveAttribute('data-m8-report-id',latest.id);
 const otherTab=await page.context().newPage();
 await otherTab.goto(page.url());
 await expect(otherTab.locator('#m8-report-state')).toContainText('Результат готов');
 await page.locator('#report-back-button').click();
 await page.locator('#dashboard-panel .user-chip').click(); await page.locator('#dashboard-restart-button').click();
 await page.getByRole('dialog', { name: 'Выйти из кабинета?' }).getByRole('button', { name: 'Выйти' }).click();
 await expect(page.locator('#email-input')).toBeVisible();
 await login(page,stand,'other@example.test');
 await otherTab.bringToFront(); await otherTab.evaluate(()=>window.dispatchEvent(new Event('focus')));
 await expect(otherTab.locator('#auth-panel')).toBeVisible();
 await expect(otherTab.locator('#m8-report-metadata')).toBeEmpty();
 await expect(otherTab.locator('#profile-history-list')).toBeEmpty();
 expect(await (await page.request.get(`${stand.url}/users/assessment/m8/history`)).json()).toMatchObject({cycles:[],reports_total:0});
 await otherTab.close();
});


test('S10.4 owner profile, 403, logout, late response and account switch',async({page,stand},info)=>{
 // A cold lazy screen must not make the navigation helper click repeatedly.
 // Those extra opens can finish after PATCH and erase its success feedback.
 let profileLoads=0;
 page.on('request',request=>{
   if(new URL(request.url()).pathname.endsWith('/profile-summary'))profileLoads++;
 });
 await page.route('**/web/dist/profile-*.js',async route=>{
   const response=await route.fetch();
   await new Promise(resolve=>setTimeout(resolve,350));
   await route.fulfill({response});
 });
 await login(page,stand);
 const settings=async()=>{
   const open=()=>page.evaluate(()=>{
     const selector=!document.querySelector('#dashboard-panel')?.classList.contains('hidden')?'#dashboard-profile-button':'#welcome-profile-button';
     document.querySelector(selector)?.click();
   });
   await open();
   await expect(page.locator('#profile-panel')).toBeVisible({timeout:10000});
 };
 const logout=async()=>{
   const destination = page.locator('#dashboard-panel:visible, #prechat-panel:visible, #ai-welcome-panel:visible');
   await expect(destination.first()).toBeVisible();
   const requiresConfirmation = await page.evaluate(()=>{
     const selector=!document.querySelector('#dashboard-panel')?.classList.contains('hidden')
       ?'#dashboard-restart-button'
       :!document.querySelector('#prechat-panel')?.classList.contains('hidden')?'#prechat-exit-button':'#new-user-exit-button';
     document.querySelector(selector)?.click();
     return selector === '#dashboard-restart-button';
   });
   if (requiresConfirmation) await page.getByRole('dialog', { name: 'Выйти из кабинета?' }).getByRole('button', { name: 'Выйти' }).click();
   await expect(page.locator('#email-input')).toBeVisible();
 };
 await settings();
 await expect(page.locator('#profile-email')).toHaveValue('participant@example.test');
 await expect(page.locator('#profile-email')).toHaveAttribute('readonly','');
 expect(profileLoads,'one click must open the cold profile exactly once').toBe(1);
 await page.locator('#profile-telegram').fill('@owner_changed');await page.locator('#profile-telegram').press('Tab');
 await expect(page.locator('#profile-save-status')).toContainText('Telegram обновлен');
 await info.attach('owner-profile',{body:await page.screenshot({fullPage:true}),contentType:'image/png'});
 await page.reload();await expect(page.locator('#profile-telegram')).toHaveValue('@owner_changed');
 // Controlled 403 only checks UI handling; the same refusal is independently tested on real DB/router.
 await page.route('**/users/*/profile',async route=>route.fulfill({status:403,contentType:'application/json',body:JSON.stringify({detail:'Нет доступа к профилю.'})}));
 await page.locator('#profile-telegram').fill('@denied');await page.locator('#profile-telegram').press('Tab');
 await expect(page.locator('#profile-save-status')).toContainText('Нет доступа');
 await page.unroute('**/users/*/profile');
 await page.locator('#profile-back-button').click();
 let release;const gate=new Promise(resolve=>{release=resolve;});let captured;
 const capture=new Promise(resolve=>{captured=resolve;});
 await page.route('**/users/*/profile-summary',async route=>{
   const result=await route.fetch();captured();await gate;await route.fulfill({response:result});
 });
 await settings();await capture;
 await page.evaluate(()=>document.querySelector('#profile-back-button')?.click());
 await logout();
 await expect(page.locator('#email-input')).toBeVisible();
 await expect(page.locator('#profile-email')).toHaveValue('');
 await expect(page.locator('#profile-name')).toHaveText('');
 await expect(page.locator('#profile-total-assessments')).toHaveText('0');
 await expect(page.locator('#profile-average-score')).toHaveText('0%');
 await login(page,stand,'other@example.test',false,false);
 release();await page.unrouteAll({behavior:'wait'});
 await settings();
 await expect(page.locator('#profile-email')).toHaveValue('other@example.test');
 await expect(page.locator('#profile-telegram')).toHaveValue('@synthetic_e102');
 await expect(page.locator('#profile-panel')).not.toContainText('Синтетический участник 1');
 await info.attach('other-profile',{body:await page.screenshot({fullPage:true}),contentType:'image/png'});
 // Missing/expired authentication uses the common 401 recovery and clears the profile.
 await page.context().clearCookies();
 await page.evaluate(()=>{const input=document.querySelector('#profile-telegram');input.value='@expired';input.dispatchEvent(new Event('blur'));});
 await expect(page.locator('#email-input')).toBeVisible();
 await expect(page.locator('#profile-email')).toHaveValue('');
});

function profileReceipts(stand) {
 const result=spawnSync(python,['scripts/inspect_profile_browser.py','--state',path.join(stand.dir,'state.json')],{encoding:'utf8'});
 expect(result.status,result.stderr).toBe(0);
 return JSON.parse(result.stdout);
}
test('P10.5 fresh profile, lost confirmation response, reload and first AS',async({page,stand},info)=>{
 const before=profileReceipts(stand);
 expect(before.profiles).toEqual([]);expect(before.user_context_count).toBe(0);expect(before.cycles).toEqual([]);
 let lost=true;
 await page.route('**/users/agent/profile/confirm',async route=>{
   if(!lost){await route.continue();return;}
   lost=false;
   const response=await route.fetch();expect(response.status()).toBe(200);
   await route.abort('failed');
 });
 // Keep the real first submit: the server commits but the browser loses its response.
 await page.goto(stand.url);
 await page.locator('#email-input').fill('participant@example.test');await page.locator('#request-magic-link-button').click();
 await page.locator('#magic-token-input').fill(stand.state.password);await page.locator('#verify-magic-link-button').click();
 const continueButton=page.getByRole('button',{name:'Продолжить',exact:true});
 const confirmButton=page.getByRole('button',{name:'Подтвердить профиль',exact:true});
 await expect(continueButton.or(confirmButton)).toBeVisible();
 if(await continueButton.isVisible())await continueButton.click();
 await expect(confirmButton).toBeEnabled();
 await page.locator('[name="full_name"]').fill('Синтетический участник приёмки');
 await page.locator('[name="position"]').fill('Эксперт по программам');
 await page.locator('[name="duties"]').fill('Согласовать план разработки программ');
 await page.locator('[name="role_profile_version_id"]').selectOption({label:'Менеджер проекта, продукта или процесса · версия 1'});
 await page.locator('[name="assessment_configuration_id"]').selectOption({label:'E10.2 controlled catalog'});
 await confirmButton.click();
 await expect(page.locator('#chat-error')).toBeVisible();
 const committed=profileReceipts(stand);expect(committed.profiles).toHaveLength(1);
 await info.attach('lost-confirmation-response',{body:await page.screenshot({fullPage:true}),contentType:'image/png'});
 await confirmButton.click();
 await expect(page.locator('#assessment-action-button')).toBeVisible();
 expect(profileReceipts(stand)).toEqual(committed);
 await page.reload();
 await start(page);
 const after=profileReceipts(stand);
 expect(after.profiles).toEqual(committed.profiles);expect(after.cycles).toHaveLength(1);
 expect(after.cycles[0].personalized_profile_id).toBe(after.profiles[0].id);
 expect(after.cycles[0].organization_id).toBe(after.profiles[0].organization_id);
 expect(after.cycles[0].owner_user_id).toBe(before.owner);
 expect(after.cycles[0].profile_ref_json.checksum).toBe(after.profiles[0].checksum);
 expect(after.cycles[0].situations).toBe(1);
 await info.attach('profile-cycle-receipts',{body:JSON.stringify({before,committed,after},null,2),contentType:'application/json'});
});
test('P10.5 ready profile with no admitted catalog',async({page,stand},info)=>{
 await login(page,stand,'participant@example.test',true);
 const ready=profileReceipts(stand);expect(ready.profiles[0].status).toBe('ready');
 await page.locator('#assessment-action-button').click();
 await completeAcquaintance(page);
 await expect(page.locator('#onboarding-panel')).toBeHidden();
 await page.reload();
 await expect(page.locator('#dashboard-panel')).toBeVisible();
 await expect(page.locator('#current-assessments')).toContainText('Знакомство с оценкой');
 await expect(page.locator('#assessment-action-button')).toHaveText('Продолжить знакомство');
 expect(profileReceipts(stand)).toEqual(ready);
 await expect(page.getByRole('button',{name:'Подтвердить профиль',exact:true})).toBeHidden();
 await info.attach('ready-no-catalog',{body:await page.screenshot({fullPage:true}),contentType:'image/png'});
 await info.attach('no-empty-cycle',{body:JSON.stringify(ready,null,2),contentType:'application/json'});
});


// G10.7: independent integrated path, no legacy fixture or HTTP route replacement.
test('G10.7 fresh participant, immutable M4, logout history and independent Cycle',async({page,stand},info)=>{
 test.setTimeout(240000);
 const before=profileReceipts(stand);
 expect(before.user_context_count).toBe(0);expect(before.profiles).toEqual([]);expect(before.cycles).toEqual([]);
 expect(Object.values(before.output_counts).every(n=>n===0)).toBe(true);
 await info.attach('G01-empty-owner-inputs-and-all-outputs',{body:JSON.stringify(before,null,2),contentType:'application/json'});
 await login(page,stand,'participant@example.test',true);
 const ready=profileReceipts(stand);expect(ready.profiles).toHaveLength(1);
 await start(page);await answer(page);
 await page.locator('#interview-finish-button').click();
 await expect(page.locator('#interview-messages')).toContainText(fixture.question,{timeout:30000});
 await answer(page,fixture.clarification_answer);await page.locator('#interview-finish-button').click();
 const first=await report(page,stand,info);
 const resultUrl=`${stand.url}/users/assessment/m8/cycles/${first.cycle_id}/results`;
 const results=await (await page.request.get(resultUrl)).json();
 const after=profileReceipts(stand);
 expect(after.cycles[0].owner_user_id).toBe(before.owner);
 expect(after.cycles[0].personalized_profile_id).toBe(ready.profiles[0].id);
 expect(after.cycles[0].organization_id).toBe(ready.profiles[0].organization_id);
 expect(after.cycles[0].profile_ref_json.checksum).toBe(ready.profiles[0].checksum);
 expect(results.results.personalized_profile_snapshot.content.user_context.position_or_status).toBe('Эксперт по программам');
 expect(first.c67.recommendations).toBeUndefined();
 expect(first.c67.descriptive.input).toBeUndefined();
 const projection=JSON.stringify(first.c67);
 expect(projection).not.toContain('participant@example.test');expect(projection).not.toContain('full_name');
 await page.locator('#report-back-button').click();
 await page.locator('#dashboard-panel .user-chip').click();await page.locator('#dashboard-restart-button').click();
 await page.getByRole('dialog', { name: 'Выйти из кабинета?' }).getByRole('button', { name: 'Выйти' }).click();
 await expect(page.locator('#email-input')).toBeVisible();
 await page.context().clearCookies();await page.evaluate(()=>{localStorage.clear();sessionStorage.clear();});
 await login(page,stand,'participant@example.test',false,true,true);
 await openCompletedReport(page,1,first.cycle_id);
 await expect(page.locator('#report-download-button')).toHaveAttribute('data-m8-report-id',first.id);
 expect(await (await page.request.get(`${stand.url}/users/assessment/m8/reports/${first.id}`)).json()).toEqual(first);
 expect(await (await page.request.get(resultUrl)).json()).toEqual(results);
 expect(profileReceipts(stand)).toEqual(after); // No hidden re-evaluation on login/read.
 const download=page.waitForEvent('download');await page.locator('#report-download-button').click();
 const pdf=path.join(stand.dir,'relogin.pdf');await (await download).saveAs(pdf);
 const checked=spawnSync(python,['scripts/verify_browser_pdf.py',pdf,path.join(stand.dir,'report.json')],{encoding:'utf8'});
 expect(checked.status,checked.stderr).toBe(0);
 await info.attach('G02-relogin-pdf',{path:pdf,contentType:'application/pdf'});
 await page.locator('#report-back-button').click();
 await startIndependentCycle(page,stand);await answer(page);await page.locator('#interview-finish-button').click();
 await expect(page.locator('#interview-messages')).toContainText(fixture.question,{timeout:30000});
 await answer(page,fixture.clarification_answer);await page.locator('#interview-finish-button').click();
 const secondDir=path.join(stand.dir,'G03-second');fs.mkdirSync(secondDir);
 const second=await report(page,{...stand,dir:secondDir},info);
 expect(second.cycle_id).not.toBe(first.cycle_id);expect(second.results_revision_id).not.toBe(first.results_revision_id);
 expect(second.c67.cycle_id).toBe(second.cycle_id);
 const regenerateUrl=`${stand.url}/users/assessment/m8/cycles/${first.cycle_id}/reports/regenerate`;
 const regenerated=await page.request.post(regenerateUrl,{data:{idempotency_key:'G03-representation'}});
 expect(regenerated.status()).toBe(404);const revision=first;
 expect(await (await page.request.get(resultUrl)).json()).toEqual(results);
 expect(await (await page.request.get(`${stand.url}/users/assessment/m8/reports/${first.id}`)).json()).toEqual(first);
 await page.locator('#report-back-button').click();
 await expect(completedCycleCards(page)).toHaveCount(2);
 const history=await (await page.request.get(`${stand.url}/users/assessment/m8/history`)).json();
 expect(history.assessments_total).toBe(2);expect(history.reports_total).toBe(2);
 const firstHistory=history.cycles.find(item=>item.cycle_id===first.cycle_id);
 expect(firstHistory).toBeTruthy();expect(firstHistory.versions).toHaveLength(1);
 await info.attach('G03-two-independent-results',{body:await page.screenshot({fullPage:true}),contentType:'image/png'});
 await info.attach('G01-03-receipts',{body:JSON.stringify({before,ready,after,final:profileReceipts(stand),first,second,revision,results},null,2),contentType:'application/json'});
});
