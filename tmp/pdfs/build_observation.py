import sys
sys.path.insert(0,'/tmp/cbvms-pdf-deps')
from reportlab.pdfgen import canvas
from reportlab.lib import colors
from reportlab.platypus import Table, TableStyle, Paragraph
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.enums import TA_CENTER
from xml.sax.saxutils import escape
OUT='output/pdf/CBVMS_System_Aligned_Observation_Sheet.pdf'
W,H=1190.55,841.89
M=42; CW=W-2*M
navy=colors.HexColor('#19365d'); gold=colors.HexColor('#e9ad33'); pale=colors.HexColor('#eef3f9'); line=colors.HexColor('#c7d2e2')
c=canvas.Canvas(OUT,pagesize=(W,H)); c.setTitle('CBVMS - System-Aligned Detection and Student Alert Observation Sheet'); c.setAuthor('CBVMS')
styles={k:ParagraphStyle(k,fontName='Helvetica',fontSize=s,leading=s+2.5,textColor=colors.HexColor('#243144'),alignment=a) for k,s,a in [('body',9,0),('small',8,0),('cell',8.4,0),('center',8.4,TA_CENTER),('white',8.6,TA_CENTER)]}
styles['white'].textColor=colors.white

def p(t,style='body'):return Paragraph(t,styles[style])
def block(t,y,h=35,bg=pale):
 c.setFillColor(bg);c.rect(M,y-h,CW,h,fill=1,stroke=0)
 q=p(t);a,b=q.wrap(CW-20,h);q.drawOn(c,M+10,y-8-b);return y-h-9

def band(t,y):
 c.setFillColor(gold);c.rect(M,y-23,CW,23,fill=1,stroke=0);c.setFillColor(navy);c.setFont('Helvetica-Bold',11);c.drawString(M+10,y-16,t);return y-23

def table(headers,rows,widths,y,rowheight=None):
 data=([ [p(h,'white') for h in headers] ] if headers else [])+[[p(str(x),'cell') for x in r] for r in rows]
 t=Table(data,colWidths=[CW*v for v in widths],rowHeights=rowheight)
 ts=[('VALIGN',(0,0),(-1,-1),'MIDDLE'),('LEFTPADDING',(0,0),(-1,-1),7),('RIGHTPADDING',(0,0),(-1,-1),7),('TOPPADDING',(0,0),(-1,-1),3),('BOTTOMPADDING',(0,0),(-1,-1),3),('GRID',(0,0),(-1,-1),.5,line)]
 if headers:ts += [('BACKGROUND',(0,0),(-1,0),navy),('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.white,pale])]
 else:ts += [('ROWBACKGROUNDS',(0,0),(-1,-1),[colors.white,pale])]
 t.setStyle(TableStyle(ts));w,h=t.wrap(CW,H);t.drawOn(c,M,y-h);return y-h-10

def header(title,subtitle):
 y=H-38;c.setFillColor(navy);c.rect(M,y-55,CW,55,fill=1,stroke=0)
 c.setFillColor(colors.white);c.setFont('Helvetica-Bold',14);c.drawString(M+12,y-22,title)
 c.setFont('Helvetica',9.5);c.drawString(M+12,y-41,subtitle);return y-64

def footer(n):
 c.setStrokeColor(line);c.line(M,40,W-M,40);c.setFont('Helvetica',8);c.setFillColor(navy)
 c.drawString(M,27,'CBVMS | System-aligned completion | Prepared 18 November 2026 | Code review, not a physical test report')
 c.drawRightString(W-M,27,f'Page {n} of 3');c.showPage()

y=header("DR. YANGA'S COLLEGES, INC. - COMPUTER-VISION BASED VIOLATION MONITORING SYSTEM",'Technology and Engineering College for Humanity | Detection and Student Alert Observation Sheet')
y=block('<b>Module &amp; Verification Scope:</b> Current uniform classification, guarded incident recording and student notifications. Retains the Near (1.5 m), Middle (3.0 m) and Far (4.5 m) trial plan. Earring detection is retired. No physical trials or notification deliveries were performed for this completion.',y,43)
y=band('1. TEST ENVIRONMENT & RECORDED CONFIGURATION',y)
rows=[['<b>Observer / Run Info</b>','Observer: Code review only; field observer not assigned.<br/>Prepared: 18 Nov 2026 (PHT). Physical run ID/time: Not recorded.','<b>App &amp; Hardware</b>','Local code reference: 7d2acc4 plus working files.<br/>Trial camera, resolution, FPS and mount height: Not recorded.'],['<b>Environment</b>','Indoor/outdoor: Not recorded. Lighting: Not measured.<br/>Network conditions: Not tested.','<b>Distance Plan</b>','Near: 1.5 m (4 planned trials). Middle: 3.0 m (3).<br/>Far: 4.5 m (3). Ranges not physically verified.'],['<b>Model &amp; Controls</b>','Uniform: Supported; active model readiness not tested.<br/>Earring: Retired. Uniform incident cooldown: 300 seconds.','<b>Alert &amp; DB Setup</b>','Portal, SMTP and SMS: Supported; delivery not tested.<br/>Isolated test DB/aliases: Not provisioned for this review.'],['<b>Codebase &amp; Privacy</b>','Uniform labels: correct_uniform / wrong_uniform.<br/>Accepted detections require reliable identity and eligibility.','<b>Record &amp; Review</b>','Suspected uniform violation; initial status pending_review.<br/>Use anonymized aliases and actual incident IDs in testing.']]
y=table(None,rows,[.15,.35,.15,.35],y)
y=band('2. EXECUTIVE RESULTS SUMMARY (ACROSS ALL SERIES)',y)
y=table(['Test Condition','Trials','Correct Outputs','Accuracy (%)','False Detections','Misses','Portal Alerts','Emails Sent','SMS Sent'],[['Series A: Correct Uniform Control','0 / 10 run','Not tested','Not measured','Not tested','N/A','Not tested','Not tested','Not tested'],['Series B: Wrong Uniform Violation','0 / 10 run','Not tested','Not measured','N/A','Not tested','Not tested','Not tested','Not tested'],['Series C: Earring Classifier (Retired)','N/A','N/A','N/A','N/A','N/A','N/A','N/A','N/A']],[.24,.08,.10,.10,.105,.075,.10,.10,.10],y)
y=band('3. DISTANCE PERFORMANCE BREAKDOWN',y)
y=table(['Condition','Distance Bands','Planned Range (m)','Planned Trials','Correct Outputs','Misses / FD','Mean Portal Delay'],[['Series A: Correct Uniform','Near / Middle / Far','1.5 / 3.0 / 4.5','4 / 3 / 3','Not tested','Not tested','Not measured'],['Series B: Wrong Uniform','Near / Middle / Far','1.5 / 3.0 / 4.5','4 / 3 / 3','Not tested','Not tested','Not measured'],['Series C: Earring Classifier','N/A - retired','N/A','N/A','N/A','N/A','N/A']],[.24,.15,.15,.10,.12,.11,.13],y)
y=band('4. OBSERVER FINDINGS & VERIFICATION SIGN-OFF',y)
y=block('<b>Detection &amp; Alert Pattern:</b> Correct-uniform output should not create a uniform incident. Accepted wrong-uniform evidence is saved only after identity, eligibility, freshness and cooldown checks. Publication creates a portal notice and opens a 120-hour appeal window. Uniform email and SMS dispatch depend on configuration and valid contact details; successful delivery has not been verified.<br/><b>Logged Evidence / Incident IDs:</b> No physical trial records, confidence measurements or delivery logs generated or verified for this sheet.<br/><b>Distance or Setup Limitations:</b> The 1.5-4.5 m bands are a test plan, not validated operating limits. Accuracy and latency require controlled trials.<br/><b>Observer Signature &amp; Date:</b> Not signed; actual observer required. &nbsp;&nbsp; <b>Reviewer Signature &amp; Date:</b> Not signed; actual reviewer required.',y,105)
q=p('Sources: core/live_pipeline.py; core/live_state.py; core/violation_engine.py; database/db_manager.py; database/sms_notifications.py.','small');q.wrap(CW,25);q.drawOn(c,M,y-12)
assert y>55,y
footer(1)

cols=[.045,.065,.19,.12,.075,.065,.12,.12,.10,.10]
heads=['Trial','Dist. (m)','Lighting / Pose','Output Label','Conf.','Pass?','Incident ID','Portal','Email','SMS']
poses=['Front','Front','Slight angle','Walking','Front','Slight angle','Walking','Front','Slight angle','Walking']
dists=['1.5']*4+['3.0']*3+['4.5']*3

y=header('SERIES A & SERIES B - UNIFORM CLASSIFICATION TRIAL LOGS','Model reference: configured output models/uniform_cls.pt; active runtime artifact/version not verified')
y=block('<b>Subject Pool:</b> Proposed anonymized aliases SUBJ-A01..A10 and SUBJ-B01..B10; not enrolled for this review. <b>Cooldown Control:</b> Use distinct authorized test identities or adequately spaced trials. <b>Legend:</b> NT = Not tested; NM = Not measured; NR = No trial record. Distances and poses below are planned.',y,43)
for series,title,expected in [('A','CORRECT UNIFORM CONTROL','Expected: correct_uniform; no uniform incident or uniform-related portal, email or SMS alert.'),('B','WRONG UNIFORM VIOLATION','Expected: wrong_uniform; accepted evidence creates a suspected incident; verify portal, email and configured SMS separately.')]:
 y=band(f'SERIES {series} - {title} (10 PLANNED TRIALS)',y)
 y=block(expected,y,27)
 rows=[[f'{i+1:02}',dists[i],f'Light: NM / {poses[i]}','NT','NM','NT','NR','NT','NT','NT'] for i in range(10)]
 y=table(heads,rows,cols,y,rowheight=19)
 y=block(f'<b>Series {series} Tally:</b> Completed: 0 / 10 | Correct outputs: NT | '+('False detections: NT' if series=='A' else 'Misses: NT')+' | Portal alerts: NT | Email: NT | SMS: NT | Mean delivery delay: NM.',y,28)
q=p('Verification note: Multi-frame confirmation and guarded persistence determine acceptance. A single classifier output is not evidence of a saved incident or delivered alert.','small');q.wrap(CW,25);q.drawOn(c,M,y-12)
assert y>55,y
footer(2)

y=header('SERIES C - OPTIONAL EARRING CLASSIFIER TRIAL LOG','Protocol Status: Not applicable - earring detection is retired in the current live system')
y=block('<b>Model Reference:</b> No active live earring model applies. <b>Subject Pool:</b> N/A. <b>Expected Outcome:</b> The live checker cannot enable earring checks, and live-state processing ignores retired earring evidence. No new live earring incident or related notification is expected.',y,43)
y=band('SERIES C - EARRING VIOLATION & DISTANCE SENSITIVITY LOG (10 TEMPLATE SLOTS)',y)
y=table(heads,[[f'{i+1:02}','N/A','N/A - retired','N/A','N/A','N/A','N/A','N/A','N/A','N/A'] for i in range(10)],cols,y,rowheight=28)
y=block('<b>Series C Tally:</b> Conducted: 0 | Correct outputs: N/A | Misses: N/A | False detections: N/A | Portal alerts: N/A | Email: N/A | SMS: N/A | Mean delay: N/A.',y,30)
y=band('PROTOCOL & CODEBASE VERIFICATION NOTES (SERIES C)',y)
y=block('<b>1. Channel Behavior Confirmation:</b> Earring checks are retired. Legacy model declarations or compatibility fields do not establish active live detection. The original sample earring results and incident IDs are not applicable to this version.<br/><br/><b>2. Spatial Resolution Threshold:</b> N/A. No current earring distance, confidence, accuracy or motion-performance claim can be made from this review.<br/><br/><b>3. Cooldown Isolation:</b> N/A for the retired earring feature. Uniform incidents use a five-minute duplicate-suppression check. Test with isolated data and authorized test identities.<br/><br/><b>4. Notification Scope Correction:</b> SMS is implemented through a transactional outbox. It requires a valid mobile number and provider configuration. Queueing is not proof of delivery; confirm the actual result during a controlled uniform test.<br/><br/><b>5. Completion Status:</b> All fields are completed with code-supported behavior, explicit test status or N/A. No fabricated accuracy values, signatures, incident IDs or delivery measurements are included.',y,172)
q=p('Sources: core/violation_engine.py (retired switch); core/live_state.py (ignored earring evidence); core/live_pipeline.py (uniform persistence); database/db_manager.py (publication); database/sms_notifications.py (SMS queue). Source template: supplied CBVMS Sample Accomplished Observation Sheet.','small');w,h=q.wrap(CW,50);q.drawOn(c,M,y-h)
assert y-h>55,(y,h)
footer(3)
c.save()
print(OUT)
