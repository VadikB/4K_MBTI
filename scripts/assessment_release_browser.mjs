/** Native HTTP/auth/PG report check on an explicitly retained owned acceptance DB. */
import { chromium, expect } from '@playwright/test';
import fs from 'node:fs/promises';
import path from 'node:path';
import {spawn} from 'node:child_process';
const directory=path.resolve(process.argv[2]||'');
if (!directory.startsWith('/private/tmp/')) throw new Error('PRIVATE_OWNED_EVIDENCE_REQUIRED');
const state=JSON.parse(await fs.readFile(path.join(directory,'state.json'),'utf8'));
if (!state.database.startsWith('product4k_pytest_')) throw new Error('OWNED_DATABASE_REQUIRED');
const timeline=JSON.parse(await fs.readFile(path.join(directory,'timeline.json'),'utf8'));
const receipt=timeline.findLast(x=>x.event==='PASS');if(!receipt)throw new Error('ACCEPTANCE_PASS_REQUIRED');
const base=`http://127.0.0.1:${state.port}`;
const log=await fs.open(path.join(directory,'browser-app.log'),'w',0o600);
const server=spawn('.venv/bin/python',['-B','scripts/test_stand.py','serve','--state',path.join(directory,'state.json')],
  {env:{...process.env,PYTHON_DOTENV_DISABLED:'1'},stdio:['ignore',log.fd,log.fd]});
let browser;const metrics=[];
try {
 await expect.poll(async()=>{try{return (await fetch(base+'/health/ready')).status;}catch{return 0;}},{timeout:30000}).toBe(200);
 browser=await chromium.launch({headless:true});
 for (const width of [1440,390,320]) {
  const context=await browser.newContext({viewport:{width,height:900},locale:'ru-RU'});
  await context.addCookies([{name:state.acceptance.cookie_name,value:state.acceptance.owner_token,url:base}]);
  const page=await context.newPage();
  await page.goto(`${base}/?screen=report&cycle_id=${receipt.assessment_id}&report_id=${receipt.report_id}`);
  await expect(page.locator('#m8-report-state')).toHaveText('Результат готов',{timeout:30000});
  const points=await page.locator('.m8-radar-point').count();const bars=await page.locator('.m8-score-bar').count();
  if(width===1440)expect(points).toBeGreaterThan(0);else expect(bars).toBeGreaterThan(0);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=document.documentElement.clientWidth)).toBe(true);
  await page.screenshot({path:path.join(directory,`report-${width}.png`),fullPage:true});
  const pdf=await context.request.get(`${base}/users/assessment/m8/reports/${receipt.report_id}/pdf`);
  expect(pdf.status()).toBe(200);expect((await pdf.body()).subarray(0,4).toString()).toBe('%PDF');
  metrics.push({width,points,bars,pdf_status:pdf.status(),status:'PASS'});await context.close();
 }
 await fs.writeFile(path.join(directory,'browser-summary.json'),JSON.stringify({scope:'OWNED_SYNTHETIC_REAL_HTTP_PG_AUTH_REPORT_RADAR_PDF',
  assessment_id:receipt.assessment_id,report_id:receipt.report_id,metrics},null,2),{mode:0o600});
 console.log(JSON.stringify({directory,metrics}));
} finally {
 if(browser)await browser.close();
 if(server.exitCode===null){const stopped=new Promise(resolve=>server.once('exit',resolve));server.kill('SIGTERM');
  await Promise.race([stopped,new Promise(resolve=>setTimeout(resolve,5000))]);if(server.exitCode===null){server.kill('SIGKILL');await stopped;}}
 await log.close();
}
