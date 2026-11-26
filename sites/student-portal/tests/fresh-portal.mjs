/** Rehearse a prepared private seed against an exact saved deployed Worker. */
import {Miniflare} from 'miniflare';
import {mkdtemp,readFile,rm,writeFile} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {resolve,join} from 'node:path';
import {createHash,pbkdf2Sync,randomBytes} from 'node:crypto';
import assert from 'node:assert/strict';

const release=resolve(process.argv[2]);
const bundle=JSON.parse(await readFile(join(release,'prepared/bundle.json'),'utf8'));
const schema=JSON.parse(await readFile(join(release,'cloud-schema-before.json'),'utf8'));
const directory=await mkdtemp(join(tmpdir(),'cbvms-fresh-portal-'));
const digest=value=>createHash('sha256').update(value).digest('hex');
let mf;
try {
  const moduleDir=join(release,'live-modules');
  mf=new Miniflare({modulesRoot:moduleDir,rootPath:directory,modules:true,
    scriptPath:join(moduleDir,'worker.js'),compatibilityDate:'2026-05-15',
    compatibilityFlags:['nodejs_compat'],bindings:{SYNC_KEY:'isolated-fixture-only',RECOVERY_HMAC_KEY:'isolated-recovery-fixture-key'},
    d1Databases:['DB'],r2Buckets:['BUCKET'],
    durableObjects:{PASSWORD_CRYPTO:{className:'PasswordCrypto',useSQLite:true}},
    serviceBindings:{ASSETS:()=>new Response('Isolated fixture assets')}});
  const db=await mf.getD1Database('DB'),bucket=await mf.getR2Bucket('BUCKET');
  for(const item of schema)if(!item.name.startsWith('_cf_'))await db.prepare(item.sql).run();
  await db.prepare("INSERT INTO campus_sync_control(singleton,source_id,writer_id) VALUES(1,'fixture','writer')").run();
  for(const s of bundle.students){
    await db.prepare('INSERT INTO portal_students(id,email,name,snapshot,synced_at,active) VALUES(?,?,?,?,?,?)')
      .bind(s.id,s.email,s.name,JSON.stringify(s.snapshot),new Date().toISOString(),Number(s.active)).run();
    const a=s.account;
    await db.prepare('INSERT INTO portal_accounts(student_id,username,password_hash,must_change_password,credential_version) VALUES(?,?,?,?,?)')
      .bind(s.id,a.username,a.password_hash,Number(a.must_change_password),a.credential_version).run();
  }
  for(const p of bundle.preferences)await db.prepare('INSERT INTO portal_preferences(student_id,value) VALUES(?,?)').bind(p.student_id,p.value).run();
  for(const item of bundle.evidence){
    const blob=await readFile(join(release,'prepared',item.path));assert.equal(digest(blob),item.sha256);
    await bucket.put(item.key,blob);
  }
  async function call(path,data,headers={}){
    return mf.dispatchFetch('https://portal.test'+path,{method:data===undefined?'GET':'POST',
      headers:{'Content-Type':'application/json',Origin:'https://portal.test',...headers},
      ...(data===undefined?{}:{body:JSON.stringify(data)})});
  }
  assert.equal((await call('/api/me')).status,401);
  assert.equal((await call('/api/sync/audit')).status,401);
  let histories=0,evidence=0;
  for(const s of bundle.students){
    if(!s.active)continue;
    // Disposable local sessions let us verify real projections without passwords.
    // Existing real account hashes are unchanged, including first-login restrictions.
    const token=randomBytes(32).toString('hex'),csrf=randomBytes(32).toString('hex');
    await db.prepare('INSERT INTO portal_sessions(token_hash,student_id,credential_hash,csrf,expires) VALUES(?,?,?,?,?)')
      .bind(digest(token),s.id,digest(s.account.password_hash),csrf,Date.now()+600000).run();
    const headers={Cookie:'__Host-cbvms_session='+token,'X-CSRF-Token':csrf};
    if(s.account.must_change_password){
      assert.equal((await call('/api/page?page=dashboard',undefined,headers)).status,403);
      // Unlock only this isolated fixture to exercise its pages, then restore.
      await db.prepare('UPDATE portal_accounts SET must_change_password=0 WHERE student_id=?').bind(s.id).run();
    }
    for(const page of ['dashboard','violations','appeals','notifications','profile','settings','report']){
      const response=await call('/api/page?page='+page,undefined,headers);
      assert.equal(response.status,200,'Owned page must load');
      const data=await response.json();
      assert.ok(!JSON.stringify(data).includes('password_hash'));
    }
    const own=s.snapshot.violations||[];
    for(const v of own.filter(v=>v.has_snapshot)){
      const response=await call('/api/evidence?id='+v.id,undefined,headers);
      assert.equal(response.status,200);assert.equal(digest(Buffer.from(await response.arrayBuffer())),v.evidence_sha256);evidence++;
    }
    const foreign=bundle.students.filter(x=>x.id!==s.id).flatMap(x=>x.snapshot.violations||[])[0];
    if(foreign)assert.equal((await call('/api/evidence?id='+foreign.id,undefined,headers)).status,404);
    assert.equal((await call('/api/preferences',{dark_mode:true},{...headers,'X-CSRF-Token':'wrong'})).status,403);
    await db.prepare('UPDATE portal_accounts SET must_change_password=? WHERE student_id=?').bind(Number(s.account.must_change_password),s.id).run();
    histories++;
  }
  // Known synthetic login checks actual PasswordCrypto and cookie issuance.
  const salt='0123456789abcdef0123456789abcdef',pass='Isolated portal test passphrase';
  const hash=`pbkdf2_sha256$v1$600000$${salt}$${pbkdf2Sync(pass,Buffer.from(salt,'hex'),600000,32,'sha256').toString('hex')}`;
  await db.prepare("INSERT INTO portal_students VALUES('FIXTURE-LOGIN','fixture@invalid.test','Fixture','{}',?,1)").bind(new Date().toISOString()).run();
  await db.prepare("INSERT INTO portal_accounts(student_id,username,password_hash,must_change_password,credential_version) VALUES('FIXTURE-LOGIN','FIXTURE-LOGIN',?,0,1)").bind(hash).run();
  assert.equal((await call('/api/login',{username:'FIXTURE-LOGIN',password:'wrong'})).status,401);
  const login=await call('/api/login',{username:'FIXTURE-LOGIN',password:pass});assert.equal(login.status,200);
  assert.match(login.headers.get('set-cookie'),/HttpOnly/);assert.match(login.headers.get('set-cookie'),/Secure/);
  const report={passed:true,students:histories,original_evidence_verified:evidence,
    objects:bundle.evidence.length,synthetic_password_login:true,owner_isolation:true,csrf:true,
    exact_deployed_modules:true,real_student_password_login:false};
  await writeFile(join(release,'rehearsal.json'),JSON.stringify(report,null,2),{mode:0o600});
  console.log(JSON.stringify(report));
}finally{await mf?.dispose();await rm(directory,{recursive:true,force:true});}
