/** Isolated legacy-hash registration and lifecycle ownership checks. */
import {createRequire} from 'node:module';
import {mkdtemp,readFile,rm,writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {createHash,pbkdf2Sync} from 'node:crypto';
import assert from 'node:assert/strict';
const require=createRequire(import.meta.url);
const {transform}=require('esbuild');
const {Miniflare}=require('miniflare');
const dir=await mkdtemp(join(tmpdir(),'cbvms-fresh-registration-'));
let mf;
try {
  const source=await readFile('lib/campus-registration.ts','utf8');
  const compiled=await transform(source+'\nexport default {fetch(r,e){return campusRegistration(r,e)}}',{loader:'ts',format:'esm'});
  await writeFile(join(dir,'worker.mjs'),compiled.code);
  mf=new Miniflare({rootPath:dir,modulesRoot:dir,modules:true,scriptPath:join(dir,'worker.mjs'),
    compatibilityDate:'2026-05-15',compatibilityFlags:['nodejs_compat'],
    bindings:{CAMPUS_REGISTRATION_KEY:'fixture-only'},d1Databases:['DB']});
  const db=await mf.getD1Database('DB');
  for(const file of ['0000_furry_moira_mactaggert','0001_overrated_medusa','0002_sync_protocol','0016_campus_registration_owners']) {
    const sql=await readFile(`drizzle/${file}.sql`,'utf8');
    for(const statement of sql.replace(/^--.*$/gm,'').split(';').filter(s=>s.trim())) await db.prepare(statement).run();
  }
  const hash=createHash('sha256').update('legacy campus password').digest('hex');
  const payload={source_id:'00000000-0000-4000-8000-000000000001',lifecycle_version:0,active:true,
    profile:{student_id:'FRESH-LEGACY',name:'Fresh Legacy'},username:'fresh-legacy',password_hash:hash,
    credential_version:3,must_change_password:true};
  const call=async data=>{
    const response=await mf.dispatchFetch('https://portal.example/api/campus/registrations',{
      method:'POST',headers:{Authorization:'Bearer fixture-only','Content-Type':'application/json'},body:JSON.stringify(data)});
    return {status:response.status,data:await response.json()};
  };
  assert.equal((await call(payload)).status,201);
  let account=await db.prepare("SELECT password_hash,credential_version FROM portal_accounts WHERE student_id='FRESH-LEGACY'").first();
  assert.equal(account.password_hash,hash);
  assert.equal(account.credential_version,3);
  assert.equal((await call(payload)).data.status,'registered');
  assert.equal((await db.prepare("SELECT password_hash FROM portal_accounts WHERE student_id='FRESH-LEGACY'").first()).password_hash,hash);
  await db.prepare("INSERT INTO portal_sessions(token_hash,student_id,credential_hash,csrf,expires) VALUES('old-session','FRESH-LEGACY','credential','csrf',9999999999)").run();
  assert.equal((await call({...payload,source_id:'00000000-0000-4000-8000-000000000002',lifecycle_version:1,active:false})).data.status,'existing_account');
  assert.equal((await db.prepare("SELECT active FROM portal_students WHERE id='FRESH-LEGACY'").first()).active,1);
  assert.equal((await call({...payload,lifecycle_version:1,active:false})).data.status,'registered');
  assert.equal((await db.prepare("SELECT active FROM portal_students WHERE id='FRESH-LEGACY'").first()).active,0);
  assert.equal((await db.prepare("SELECT count(*) AS n FROM portal_sessions WHERE student_id='FRESH-LEGACY'").first()).n,0);
  assert.equal((await call({...payload,lifecycle_version:0,active:true})).status,409);
  assert.equal((await call({...payload,lifecycle_version:1,active:true})).status,409);
  assert.equal((await call({...payload,lifecycle_version:2,active:true})).data.status,'registered');
  await db.prepare("UPDATE campus_registration_owners SET access_blocked=1 WHERE student_id='FRESH-LEGACY'").run();
  assert.equal((await call({...payload,lifecycle_version:3,active:true})).data.status,'registered');
  assert.equal((await db.prepare("SELECT active FROM portal_students WHERE id='FRESH-LEGACY'").first()).active,0);
  assert.equal((await db.prepare("SELECT access_blocked FROM campus_registration_owners WHERE student_id='FRESH-LEGACY'").first()).access_blocked,1);
  const reset={...payload,profile:{student_id:'FRESH-PBKDF',name:'Fresh PBKDF'},username:'fresh-pbkdf',
    password_hash:`pbkdf2_sha256$v1$750000$${'ab'.repeat(16)}$${pbkdf2Sync('fixture',Buffer.from('ab'.repeat(16),'hex'),750000,32,'sha256').toString('hex')}`};
  assert.equal((await call(reset)).status,201);
  assert.equal((await db.prepare("SELECT password_hash FROM portal_accounts WHERE student_id='FRESH-PBKDF'").first()).password_hash,reset.password_hash);
  console.log('PASS: legacy SHA-256 and PBKDF2 hashes persist; owned recycle/restore revokes sessions, rejects foreign/stale/conflicting states, and honors independent access blocks.');
} finally {await mf?.dispose();await rm(dir,{recursive:true,force:true});}
