/* 评测控制台：所有正文使用文本节点或转义内容，页面查询不运行模型。 */
(() => {
  const state={view:new URLSearchParams(location.search).has('run')?'run':new URLSearchParams(location.search).get('view')==='learning'?'learning':'experiments',batch:new URLSearchParams(location.search).get('batch'),run:new URLSearchParams(location.search).get('run'),tab:'overview',batches:[],suites:[],detail:null,learningStatus:''};
  const content=document.getElementById('content');
  const esc=v=>String(v??'未记录').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const fmt=v=>v==null?'未知':Number(v).toLocaleString('zh-CN');
  const pretty=v=>esc(JSON.stringify(v,null,2));
  const statusLabels={passed:'通过',failed:'未通过',pending_review:'待复核',unavailable:'无法判定',planned:'已计划',queued:'排队',running:'运行中',completed:'已结束',interrupted:'已中断',error:'错误'};
  const badge=s=>`<span class="badge ${esc(s)}">${esc(statusLabels[s]||s||'未评分')}</span>`;
  const table=(headers,rows)=>`<div class="scroll"><table><thead><tr>${headers.map(h=>`<th>${esc(h)}</th>`).join('')}</tr></thead><tbody>${rows||'<tr><td colspan="9" class="empty">暂无记录</td></tr>'}</tbody></table></div>`;
  const metric=(label,value)=>`<div class="metric"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`;
  async function api(path,options={}){
    const response=await fetch(path,{headers:{'Content-Type':'application/json'},...options});
    const data=await response.json();
    if(!response.ok) throw new Error(typeof data.detail==='string'?data.detail:JSON.stringify(data.detail));
    return data;
  }
  const post=(path,data={})=>api(path,{method:'POST',body:JSON.stringify(data)});
  function error(exc){const el=document.getElementById('error');el.hidden=false;el.textContent=exc.message||String(exc);}
  const bind=(selector,event,fn)=>content.querySelectorAll(selector).forEach(el=>el.addEventListener(event,async e=>{try{await fn(e,el);}catch(exc){error(exc);}}));
  function runLinks(){bind('[data-run]','click',async(e,el)=>{state.run=el.dataset.run;state.view='run';state.tab='overview';await render();});}
  function batchSelect(){return `<label>选择实验<select id="batch-picker">${state.batches.map(b=>`<option value="${esc(b.batch_id)}" ${b.batch_id===state.batch?'selected':''}>${esc(b.name)} · ${statusLabels[b.status]||b.status}</option>`).join('')}</select></label>`;}
  async function loadBatches(){state.batches=await api('/api/batches');if(!state.batch&&state.batches.length)state.batch=state.batches[0].batch_id;}
  function bindBatch(callback){bind('#batch-picker','change',async e=>{state.batch=e.target.value;await callback();});}
  async function experiments(){
    const rows=state.batches.map(b=>`<tr><td><button class="link" data-batch="${esc(b.batch_id)}">${esc(b.name)}</button><code class="sub">${esc(b.batch_id)}</code></td><td>${badge(b.status)}</td><td>${esc(b.origin)}</td><td>${esc(b.learning_role)}</td><td>${esc(b.created_at)}</td></tr>`).join('');
    content.innerHTML=`<div class="row"><button id="new-plan" class="primary">新建实验</button><button id="import-history">导入历史目录</button></div><div class="panel">${table(['实验','执行状态','来源','学习用途','登记时间'],rows)}</div><div id="batch-detail"></div>`;
    bind('[data-batch]','click',async(e,el)=>{state.batch=el.dataset.batch;await batchDetail();});
    bind('#new-plan','click',planForm);
    bind('#import-history','click',async()=>{const path=prompt('输入已有评测批次目录，原文件只读保留');if(path){await post('/api/imports',{path});await loadBatches();await experiments();}});
    if(state.batch)await batchDetail();
  }
  async function batchDetail(){
    const batch=await api('/api/batches/'+state.batch);state.detail=batch;
    const runs=batch.runs;const counts={passed:0,failed:0,pending_review:0,unavailable:0};
    runs.forEach(r=>{if(r.assessment)counts[r.assessment.status]++;});
    const tokens=runs.map(r=>r.raw.usage?.total_tokens);const total=tokens.every(v=>v!=null)?tokens.reduce((a,b)=>a+b,0):null;
    const target=document.getElementById('batch-detail');if(!target)return;
    target.innerHTML=`<div class="heading"><h2>${esc(batch.name)}</h2><div class="row">${badge(batch.status)}${batch.status==='planned'?'<button id="start-batch" class="primary">启动冻结计划</button>':''}${batch.status==='running'?'<button id="stop-batch">停止</button>':''}<button id="sync-batch">同步 Opik</button><a href="/api/batches/${state.batch}/export?format=md">报告</a><a href="/api/batches/${state.batch}/export?format=csv">CSV</a><a href="/api/batches/${state.batch}/export?format=json">JSON</a></div></div><div class="metrics">${metric('已登记运行',runs.length)}${metric('通过 / 未通过',counts.passed+' / '+counts.failed)}${metric('待复核 / 无法判定',counts.pending_review+' / '+counts.unavailable)}${metric('实际请求',batch.calls)}${metric('总 token',fmt(total))}${metric('费用','未知')}</div>${table(['任务 / 版本','执行','总验收','目标行为','最终答复','请求 / token'],runs.map(r=>`<tr><td><button class="link" data-run="${esc(r.run_id)}">${esc(r.case_id)}</button><span class="sub">${esc(r.variant)} · 第 ${r.repeat} 次</span></td><td>${badge(r.status)}</td><td>${r.assessment?badge(r.assessment.status):'未评分'}</td><td>${r.raw.score?.behavior_passed===true?'通过':r.raw.score?.behavior_passed===false?'未通过':'未判定'}</td><td>${r.raw.completed===true?'已交付':r.raw.completed===false?'未完成':'待运行'}</td><td>${fmt(r.raw.usage?.calls)} / ${fmt(r.raw.usage?.total_tokens)}</td></tr>`).join(''))}<p class="note">待复核不计通过或失败。行为检查与最终交付分开查看；未知费用不补零。${batch.origin==='scripted'?' 本批为固定响应接线演示，token 为合成用量，不代表真实求解表现。':''}</p><details><summary>冻结计划、版本与同步状态</summary><pre>${pretty({...batch,runs:undefined})}</pre></details>`;
    runLinks();
    bind('#start-batch','click',async()=>{await post(`/api/batches/${state.batch}/start`);await loadBatches();await batchDetail();});
    bind('#stop-batch','click',async()=>{await post(`/api/batches/${state.batch}/stop`);await loadBatches();await batchDetail();});
    bind('#sync-batch','click',async()=>{const result=await post(`/api/batches/${state.batch}/sync`);await batchDetail();if(result.status==='error')throw new Error(result.error);});
  }
  async function planForm(){
    state.suites=await api('/api/suites');
    content.innerHTML=`<form id="plan-form"><div class="panel"><h2>冻结评测计划</h2><div class="fields"><label>实验名<input name="name" value="本地接线验证"></label><label>题库<select name="suite" id="suite-picker">${state.suites.map(s=>`<option>${s.suite_id}</option>`).join('')}</select></label><label>执行方式<select name="mode"><option value="scripted">固定响应：仅验证接线</option><option value="real">真实模型：会消耗额度</option></select></label><label>重复次数<input name="repeats" type="number" min="1" value="1"></label><label>单题请求上限<input name="max_calls_per_run" type="number" min="1" value="15"></label><label>全批请求上限<input name="max_total_calls" type="number" min="0" value="30"></label><label>输出上限<input name="max_tokens" type="number" min="128" value="3072"></label><label>数据用途<select name="learning_role"><option value="development">开发：允许学习</option><option value="held_out">保留：本轮不学习</option><option value="regression">旧能力回归</option></select></label><label>模型配置路径（真实运行）<input name="config_path" placeholder="D:/.../mewcode.yaml"></label><label>模型名称覆盖（可选）<input name="model"></label><label>候选 Skill 根目录（可选）<input name="skill_root"></label><label>评分口径<select name="diagnostic_policy"><option value="dimensions">分维度，诊断待复核</option><option value="frozen">题库原始口径</option></select></label></div><h3>选择题目</h3><div id="case-choices"></div><p class="note">默认比较无 Skill 与当前 Skill。新候选填写资源根目录。创建计划不会运行模型；启动才领取请求额度。</p><button class="primary">保存冻结计划</button></div></form>`;
    const choices=()=>{const suite=state.suites.find(s=>s.suite_id===document.getElementById('suite-picker').value);const swe=suite.suite_id==='swebench-lite';const form=document.getElementById('plan-form');form.elements.mode.options[0].disabled=swe;if(swe)form.elements.mode.value='real';form.elements.skill_root.disabled=swe;document.getElementById('case-choices').innerHTML=(swe?'<p class="note">SWE-bench 首批仅运行无 Skill 基线，使用固定 Linux 环境和官方测试。未装配时请先运行数据准备入口。创建计划不调用模型。</p>':'')+suite.cases.map(c=>`<label class="check"><input type="checkbox" name="case_id" value="${esc(c.case_id)}" ${c.case_id==='repair-alias'?'checked':''}>${esc(c.case_id)} · ${esc(c.skill)} · ${esc(c.split)}</label>`).join('');};choices();
    bind('#suite-picker','change',choices);
    bind('#plan-form','submit',async(e)=>{e.preventDefault();const form=new FormData(e.target);const draft=Object.fromEntries(form);draft.case_ids=form.getAll('case_id');delete draft.case_id;for(const k of ['repeats','max_calls_per_run','max_total_calls','max_tokens'])draft[k]=Number(draft[k]);draft.config_path=draft.config_path||null;draft.model=draft.model||null;draft.variants=draft.suite==='swebench-lite'?[{name:'baseline',group:'baseline'}]:[{name:'baseline',group:'baseline'},{name:draft.skill_root?'candidate':'skill',group:draft.skill_root?'candidate':'skill',skill_root:draft.skill_root||null}];delete draft.skill_root;const b=await post('/api/batches/plan',draft);state.batch=b.batch_id;await loadBatches();await experiments();});
  }
  async function cases(){
    state.suites=await api('/api/suites');
    content.innerHTML=state.suites.map(s=>`<section class="panel"><h2>${esc(s.suite_id)} · ${s.cases.length} 题</h2>${s.verification?`<details><summary>官方评分器本地校验：${esc(s.verification.status)}</summary><pre>${pretty(s.verification)}</pre></details>`:''}${s.cases.map(c=>`<details><summary>${esc(c.case_id)} · ${esc(c.skill)} · ${esc(c.difficulty||'未标注难度')}</summary><p>${esc(c.prompt)}</p><p class="muted">划分：${esc(c.split)} · 允许修改：${esc(c.allowed_changes.join(', '))}</p><code>${esc(c.revision)}</code>${c.source?`<p>来源：${esc(c.source.dataset)} · ${esc(c.source.dataset_split)}</p><p>仓库：${esc(c.source.repo)} · 基线：${esc(c.source.base_commit)}</p><details><summary>固定数据修订与 Linux 镜像</summary><pre>${pretty(c.source)}</pre></details>`:`<details><summary>初始文件</summary><pre>${pretty(c.files)}</pre></details>`}</details>`).join('')}</section>`).join('');
  }
  async function comparison(){
    if(!state.batch){content.innerHTML='<p class="empty">请先导入或创建实验</p>';return;}
    const batch=await api('/api/batches/'+state.batch);const variants=[...new Set(batch.runs.map(r=>r.variant))];
    content.innerHTML=`${batchSelect()}<div class="row"><label>基线<select id="left-variant">${variants.map(v=>`<option>${esc(v)}</option>`).join('')}</select></label><label>候选<select id="right-variant">${variants.map((v,i)=>`<option ${i===1?'selected':''}>${esc(v)}</option>`).join('')}</select></label><button id="compare-now">比较已有结果</button></div><div id="comparison-result"></div>`;
    bindBatch(comparison);
    const compare=async()=>{const result=await post('/api/comparisons',{batch_id:state.batch,baseline:document.getElementById('left-variant').value,candidate:document.getElementById('right-variant').value});document.getElementById('comparison-result').innerHTML=`<p class="note">配对 ${result.paired} 项。${esc(JSON.stringify(result.summary))}。条件不齐只供参考，pending 不计胜负。</p>${table(['任务','基线','候选','配对结论'],result.pairs.map(p=>`<tr><td>${esc(p.baseline.case_id)}</td>${[p.baseline,p.candidate].map(r=>`<td><button class="link" data-run="${esc(r.run_id)}">${badge(r.assessment?.status)}</button><span class="sub">行为：${esc(r.raw.score?.behavior_passed)} · 最终交付：${esc(r.raw.completed)}</span><span class="sub">${fmt(r.raw.usage?.calls)} 次 / ${fmt(r.raw.usage?.total_tokens)} token</span></td>`).join('')}<td>${esc(p.outcome)}<span class="sub">${esc(p.reasons.join(', '))}</span></td></tr>`).join(''))}`;runLinks();};
    bind('#compare-now','click',compare);if(variants.length>=2)await compare();
  }
  async function review(){
    if(!state.batch){content.innerHTML='<p class="empty">暂无实验</p>';return;}
    const batch=await api('/api/batches/'+state.batch);const pending=batch.runs.filter(r=>r.assessment?.status==='pending_review');
    content.innerHTML=batchSelect()+`<p class="note">先核对公开约定、最终答复和证据，再追加复核修订。组别默认不显示；原评价保留。</p>`+table(['任务','状态','操作'],pending.map(r=>`<tr><td>${esc(r.case_id)}</td><td>${badge('pending_review')}</td><td><button class="link" data-run="${esc(r.run_id)}">检查运行材料</button> <button data-review="${esc(r.run_id)}">填写复核</button></td></tr>`).join(''));
    bindBatch(review);runLinks();bind('[data-review]','click',async(e,el)=>{const reviewer=prompt('复核人');if(!reviewer)return;const choice=prompt('结论：通过 / 未通过 / 待审','待审');if(!['通过','未通过','待审'].includes(choice))throw new Error('请输入通过、未通过或待审');const reason=prompt('复核依据');if(!reason)return;await post(`/api/runs/${el.dataset.review}/assessments`,{solved:choice==='待审'?null:choice==='通过',reviewer,reason});await review();});
  }
  async function feedback(){
    if(!state.batch){content.innerHTML='<p class="empty">暂无实验</p>';return;}
    const batch=await api('/api/batches/'+state.batch);
    content.innerHTML=`${batchSelect()}<div class="row"><label>学习用途<select id="learning-role">${['unassigned','development','held_out','regression'].map(v=>`<option ${v===batch.learning_role?'selected':''}>${v}</option>`).join('')}</select></label><button id="save-role">登记用途修订</button></div><label>选择运行<select id="feedback-run">${batch.runs.map(r=>`<option value="${esc(r.run_id)}" ${r.run_id===state.run?'selected':''}>${esc(r.case_id)} / ${esc(r.variant)}</option>`).join('')}</select></label><div class="panel"><pre id="feedback-json"></pre></div>`;
    bindBatch(feedback);const load=async()=>{state.run=document.getElementById('feedback-run').value;document.getElementById('feedback-json').textContent=JSON.stringify(await api(`/api/runs/${state.run}/learning-feedback`),null,2);};bind('#feedback-run','change',load);bind('#save-role','click',async()=>{await post(`/api/batches/${state.batch}/learning-role`,{role:document.getElementById('learning-role').value});await load();});if(batch.runs.length)await load();
  }
  const learningLabels={pending:'待分析',running:'分析中',completed:'分析完成',skipped:'已跳过',failed:'分析失败',superseded:'已被新评价替代'};
  const layerLabels={agent:'Agent 行动',skill:'Skill 内容',tool:'工具实现',evaluation:'评测口径',environment:'执行环境',undetermined:'尚未归因'};
  content.addEventListener('click',event=>{
    const button=event.target.closest('[data-analysis-source]');if(!button)return;
    const panel=button.closest('.analysis-content');
    const source=panel?.querySelector(`[data-source-index="${button.dataset.analysisSource}"]`);
    if(source){source.open=true;source.scrollIntoView({block:'center'});}
  });
  function analysisPanel(input,report){
    const outcome=input.outcome;
    const verdict=v=>v===true?'是':v===false?'否':'未知';
    const sources=input.sources.map((s,i)=>`<details data-source-index="${i}"><summary>${esc(s.source_id)} · ${esc(s.kind)}${s.truncated?' · 片段已截断':''}</summary><pre>${pretty(s.locator)}</pre><pre>${esc(s.content)}</pre>${s.locator.artifact_id?`<a href="/api/artifacts/${encodeURIComponent(s.locator.artifact_id)}/download">下载原始产物</a>`:''}</details>`).join('');
    const quotes=item=>item.sources.map(q=>{const index=input.sources.findIndex(s=>s.source_id===q.source_id);return `<details><summary>${item.reference_validation==='resolved'?'程序回填原文':'历史原文引用'}：${esc(q.source_id)}${q.truncated?' · 已截断':''}</summary><pre>${esc(q.quote)}</pre>${q.locator?`<pre>${pretty(q.locator)}</pre>`:''}${index>=0?`<button data-analysis-source="${index}">定位来源片段</button>`:''}</details>`;}).join('');
    const findings=(report?.findings||[]).map(f=>`<section class="panel"><h3>${esc(layerLabels[f.layer]||f.layer)} · 待复核解释</h3><p>${esc(f.observation)}</p><p>${esc(f.interpretation)}</p>${quotes(f)}</section>`).join('');
    const lessons=(report?.lessons||[]).map(l=>`<section class="panel"><h3>${esc(layerLabels[l.layer]||l.layer)} · 待验证经验</h3><p><strong>观察：</strong>${esc(l.observation)}</p><p><strong>适用条件：</strong>${esc(l.applicability)}</p><p><strong>建议动作：</strong>${esc(l.recommended_action)}</p><p><strong>例外：</strong>${esc(l.exceptions)}</p><p class="muted">来源族：${esc(l.scope.source_family)}；来源已定位，语义及迁移收益尚未验证。</p>${quotes(l)}</section>`).join('');
    return `<div class="analysis-content"><p class="muted">${esc(input.schema_version||'历史输入')} · ${report?esc(report.schema_version||'历史报告'):'材料预览，未重新提炼'}</p><div class="metrics">${metric('问题已解决',verdict(outcome.solved))}${metric('最终交付完成',verdict(outcome.delivery_completed))}${metric('本次提炼请求',report?report.calls:0)}${metric('经验候选',report?report.lessons.length:'尚未提炼')}</div><h3>可确认的运行事实</h3>${input.observations.map(o=>`<p>${esc(o.summary)} <span class="muted">${esc(o.source_refs.join(', '))}</span></p>`).join('')}<p class="note">${esc(input.coverage.limitations.join('；'))}。${report?'提炼不会自动改写或采用 Skill。':'当前仅准备材料，尚未调用模型提炼。'}</p>${report?.error?`<p class="note">分析失败：${esc(report.error)}。已保留响应，不自动重试。</p>`:''}${findings}${report?.reference_audit?`<details><summary>引用校验补充核对（原报告保留）</summary><p>新增匹配 ${report.reference_audit.newly_matched} 项；仍拒绝 ${report.reference_audit.rejected} 项。这里只复核引用，不证明经验有效。</p><pre>${pretty(report.reference_audit)}</pre></details>`:''}<h3>待验证经验</h3>${lessons||`<p class="muted">${esc(report?.no_lesson_reason||'尚无经验候选')}</p>`}${report?.rejected?.length?`<details><summary>引用校验未通过：${report.rejected.length} 项</summary><pre>${pretty(report.rejected)}</pre></details>`:''}<details><summary>输入覆盖范围与限制</summary><pre>${pretty(input.coverage)}</pre></details><details><summary>来源片段：${input.sources.length} 项</summary>${sources}</details>${report?`<details><summary>提炼模型、用量及原始响应</summary><pre>${pretty({model:report.model,calls:report.calls,usage:report.usage,status:report.status,started_at:report.started_at,ended_at:report.ended_at})}</pre><pre>${esc(report.raw_response||'未收到正文')}</pre></details>`:''}</div>`;
  }
  async function learning(){
    if(!state.batch){content.innerHTML='<p class="empty">暂无实验</p>';return;}
    const data=await api(`/api/learning/jobs?batch_id=${encodeURIComponent(state.batch)}${state.learningStatus?'&status='+encodeURIComponent(state.learningStatus):''}`);
    const count=status=>data.counts[status]||0;
    const rows=data.jobs.map(j=>`<tr><td><button class="link" data-job="${esc(j.job_id)}">查看学习任务</button><code class="sub">${esc(j.job_id)}</code></td><td>${esc(learningLabels[j.status])}<span class="sub">${esc(j.reason)}</span></td><td><button class="link" data-run="${esc(j.run_id)}">查看原运行</button><span class="sub">评价 r${esc(j.assessment_revision)} · ${esc(j.source_family)}</span></td><td>${esc(j.created_at)}${j.started_at?`<span class="sub">开始：${esc(j.started_at)}</span>`:''}${j.ended_at?`<span class="sub">结束：${esc(j.ended_at)}</span>`:''}</td><td>${esc(j.result_ref||'未生成提炼结果')}</td></tr>`).join('');
    content.innerHTML=`${batchSelect()}<div class="row"><label>任务状态<select id="learning-status"><option value="">全部状态</option>${Object.entries(learningLabels).map(([k,v])=>`<option value="${k}" ${state.learningStatus===k?'selected':''}>${v}</option>`).join('')}</select></label><button id="sync-learning">同步本批学习任务</button><button id="learning-settings">查看反馈与数据用途</button></div><p class="note">每项任务分析一份评测结果。同步和准备材料不调用模型；真实提炼需单独启动，每项最多一次请求，不自动重试。待复核、未开放的数据和固定响应演示会跳过；相同运行与评价修订只登记一次。</p><div class="metrics">${metric('待分析',count('pending'))}${metric('分析中',count('running'))}${metric('分析完成',count('completed'))}${metric('跳过 / 被替代',count('skipped')+' / '+count('superseded'))}${metric('分析失败',count('failed'))}${metric('来源族',data.source_families)}</div><div class="learning-table">${table(['学习任务','状态与原因','评测来源','时间','提炼结果'],rows)}</div><p class="note">同题的不同组、重复运行和评价修订不增加来源族数量。任务数不代表独立案例数。</p><div id="learning-detail" class="panel" hidden></div>`;
    bindBatch(learning);
    bind('#learning-status','change',async e=>{state.learningStatus=e.target.value;await learning();});
    bind('#sync-learning','click',async()=>{await post(`/api/batches/${state.batch}/learning-sync`);await learning();});
    bind('#learning-settings','click',async()=>{state.view='feedback';await render();});
    runLinks();
    bind('[data-job]','click',async(e,el)=>{
      const detail=await api('/api/learning/jobs/'+encodeURIComponent(el.dataset.job));
      const target=document.getElementById('learning-detail');target.hidden=false;
      target.innerHTML=`<h2>学习任务详情</h2><p>${esc(learningLabels[detail.job.status])} · ${esc(detail.job.reason)}</p><p>对应 ${esc(detail.run.case_id)} / ${esc(detail.run.variant)} / 第 ${esc(detail.run.repeat)} 次</p><p><a href="/?run=${encodeURIComponent(detail.run.run_id)}">打开原运行、轨迹与证据</a></p>${detail.feedback?`<button id="prepare-learning">${detail.analysis?.input?'预览当前版本材料（不调用模型）':'准备分析材料（不调用模型）'}</button>`:`<p class="note">${esc(detail.feedback_reason)}</p>`}<div id="analysis-panel">${detail.analysis?.input?analysisPanel(detail.analysis.input,detail.analysis):''}</div><div id="learning-input-preview" class="panel" hidden></div><details><summary>调度记录与结果位置</summary><pre>${pretty(detail.job)}</pre></details><details><summary>本任务可读取的评测反馈</summary><pre>${pretty(detail.feedback||{reason:detail.feedback_reason})}</pre></details>`;
      bind('#prepare-learning','click',async(e,button)=>{button.disabled=true;try{const input=await api('/api/learning/jobs/'+encodeURIComponent(detail.job.job_id)+'/input');const preview=document.getElementById('learning-input-preview');preview.hidden=false;preview.innerHTML='<h3>当前版本材料预览</h3>'+analysisPanel(input,null);preview.scrollIntoView({block:'start'});}finally{button.disabled=false;}});
      target.scrollIntoView({block:'nearest'});
    });
  }
  const tabs={overview:'概览与结论',timeline:'完整模型调用',events:'执行事件',tools:'工具执行',context:'Skill 与压缩',diff:'文件差异',checks:'验证与评分',artifacts:'证据与原始产物',versions:'用量与版本',trace:'Opik 轨迹'};
  async function run(){
    const detail=await api('/api/runs/'+state.run);state.batch=detail.batch_id;state.detail=detail;
    content.innerHTML=`<div class="row"><button id="back-batch">返回实验</button><code>${esc(detail.run_id)}</code>${badge(detail.status)}${badge(detail.assessment?.status)}</div><div class="tabs">${Object.entries(tabs).map(([key,label])=>`<button data-tab="${key}" class="${state.tab===key?'active':''}">${label}</button>`).join('')}</div><div id="run-panel"></div>`;
    bind('#back-batch','click',async()=>{state.view='experiments';await render();});bind('[data-tab]','click',async(e,el)=>{state.tab=el.dataset.tab;await run();});await runPanel(detail);
  }
  async function artifactViewer(item,target){
    let offset=0;target.innerHTML=`<div class="row"><span class="muted">${esc(item.name)} · ${fmt(item.size)} 字节</span><a href="/api/artifacts/${encodeURIComponent(item.artifact_id)}/download">下载原文件</a></div><pre></pre><button>读取更多</button>`;
    const button=target.querySelector('button');const pre=target.querySelector('pre');const load=async()=>{const data=await api(`/api/artifacts/${encodeURIComponent(item.artifact_id)}?offset=${offset}`);pre.textContent+=data.content;offset=data.next_offset;button.hidden=!data.truncated;};button.addEventListener('click',()=>load().catch(error));await load();
  }
  async function runPanel(detail){
    const panel=document.getElementById('run-panel');const raw=detail.raw;
    if(state.tab==='overview'){
      const answer=detail.artifacts.find(a=>a.name==='answer.md');
      panel.innerHTML=`<div class="panel"><h2>${esc(detail.case_id)} / ${esc(detail.variant)}</h2><p>总验收 ${badge(detail.assessment?.status)} · 行为检查：${esc(raw.score?.behavior_passed)} · 最终答复：${esc(raw.completed)}</p><p class="muted">${esc(detail.review?.review_note||detail.assessment?.reason||'尚未完成评分')}</p></div><div class="panel"><h2>任务要求</h2><pre>${esc(detail.task?.prompt)}</pre></div><div class="panel"><h2>最终答复</h2><div id="answer"></div></div><details><summary>原评价与全部复核修订</summary><pre>${pretty(detail.assessments)}</pre></details>`;
      if(answer)await artifactViewer(answer,document.getElementById('answer'));else document.getElementById('answer').textContent='未记录最终答复';
    }else if(state.tab==='timeline'){
      const all=[];let cursor=0,more=true;while(more){const page=await api(`/api/runs/${state.run}/timeline?after=${cursor}&limit=200`);all.push(...page.rows);cursor=page.next_cursor;more=page.has_more;}
      const calls=all.filter(r=>r.data.event==='request').map(r=>r.data.call);
      panel.innerHTML=`<p class="note">展示实际发出的 system、messages、reminder 所在消息、工具 schema 和完整响应；按文本块合并，不显示单字增量。</p><div class="timeline"><div class="timeline-list">${calls.map(c=>`<button data-call="${c}">模型请求 ${c}</button>`).join('')||'<p>暂无请求记录</p>'}</div><div class="inspector" id="call-inspector"></div></div>`;
      const inspect=async call=>{const value=await api(`/api/runs/${state.run}/calls/${call}`);document.getElementById('call-inspector').innerHTML=`<h2>第 ${call} 次实际请求</h2><p class="muted">${esc(value.request.started_at||'开始时间未记录')}</p><details open><summary>模型完整返回</summary><pre>${pretty(value.responses)}</pre></details><details><summary>system / messages / tools 原始输入</summary><pre>${pretty(value.request)}</pre></details><details><summary>关联工具和证据</summary><pre>${pretty({tools:value.tools,evidence_refs:value.evidence_refs})}</pre></details><details open><summary>结束原因、耗时与 usage</summary><pre>${pretty(value.end)}</pre></details>`;};bind('[data-call]','click',async(e,el)=>inspect(el.dataset.call));if(calls.length)await inspect(calls[0]);
    }else if(state.tab==='events'||state.tab==='tools'){
      const stream=state.tab==='tools'?'tools':'events';panel.innerHTML='<div id="event-list"></div><button id="more-events">加载更多</button>';let cursor=0;const load=async()=>{const data=await api(`/api/runs/${state.run}/timeline?stream=${stream}&after=${cursor}&limit=50`);document.getElementById('event-list').insertAdjacentHTML('beforeend',data.rows.map(r=>`<details><summary>${r.sequence+1} · ${esc(r.data.type||r.data.event||r.data.phase)}</summary><pre>${pretty(r.data)}</pre></details>`).join(''));cursor=data.next_cursor;document.getElementById('more-events').hidden=!data.has_more;if(!data.available)document.getElementById('event-list').textContent='历史记录未采集该时间线；可查看模型消息中的工具结果和已登记证据。';};bind('#more-events','click',load);await load();
    }else if(state.tab==='context'){
      const related=detail.artifacts.filter(a=>/context\.json|state\.json|skill|session|preparation/.test(a.name));
      panel.innerHTML=`<details open><summary>Skill 版本与准备脚本</summary><pre>${pretty({skill_version:raw.skill_version,preparation_runs:raw.preparation_runs})}</pre></details><p class="note">压缩动作见执行事件；摘要、reminder 与工具 schema 以实际模型请求为准。下列文件保留已采集的状态和会话。</p><div id="context-files">${related.map(a=>`<button data-context-artifact="${esc(a.artifact_id)}">${esc(a.name)}</button>`).join('')}</div><div id="context-viewer"></div>`;
      bind('[data-context-artifact]','click',async(e,el)=>artifactViewer(related.find(a=>a.artifact_id===el.dataset.contextArtifact),document.getElementById('context-viewer')));
    }else if(state.tab==='diff'){
      const diffs=await api(`/api/runs/${state.run}/diff`);panel.innerHTML=diffs.map(d=>`<details open><summary>${esc(d.path)}</summary><pre>${esc(d.diff)}</pre></details>`).join('')||'<p class="empty">没有记录到修改文件</p>';
    }else if(state.tab==='checks'){
      const checks=raw.score?.checks||[];panel.innerHTML=`<div class="panel"><h2>外部评分器检查</h2>${table(['检查','类型','结果','说明'],checks.map(c=>`<tr><td>${esc(c.name||c.id)}</td><td>${esc(c.kind||c.group)}</td><td>${esc(c.passed)}</td><td>${esc(c.error||'')}</td></tr>`).join(''))}</div><details open><summary>完整评分、模型实际验证与原始复核</summary><pre>${pretty({score:raw.score,metrics:raw.metrics,review:detail.review,assessments:detail.assessments})}</pre></details>`;
    }else if(state.tab==='artifacts'){
      panel.innerHTML=`<label>查找证据、日志或文件<input id="artifact-filter" placeholder="evidence / requests / context / 文件名"></label><div id="artifact-list"></div><div class="panel" id="artifact-viewer" hidden></div>`;const listing=()=>{const query=document.getElementById('artifact-filter').value.toLowerCase();const matches=detail.artifacts.filter(a=>a.name.toLowerCase().includes(query));document.getElementById('artifact-list').innerHTML=table(['产物','大小','查看'],matches.map(a=>`<tr><td><code>${esc(a.name)}</code></td><td>${fmt(a.size)}</td><td><button class="link" data-artifact="${esc(a.artifact_id)}">展开全文</button></td></tr>`).join(''));bind('[data-artifact]','click',async(e,el)=>{const item=detail.artifacts.find(a=>a.artifact_id===el.dataset.artifact);const viewer=document.getElementById('artifact-viewer');viewer.hidden=false;await artifactViewer(item,viewer);viewer.scrollIntoView({block:'nearest'});});};bind('#artifact-filter','input',listing);listing();
    }else if(state.tab==='versions'){
      const batch=await api('/api/batches/'+detail.batch_id);panel.innerHTML=`<div class="metrics">${metric('请求',fmt(raw.usage?.calls))}${metric('总 token',fmt(raw.usage?.total_tokens))}${metric('费用',raw.usage?.monetary_cost==null?'未知':raw.usage.monetary_cost)}</div><details open><summary>用量与执行状态</summary><pre>${pretty({usage:raw.usage,error:raw.error,warnings:raw.warnings,elapsed_seconds:raw.elapsed_seconds,started_at:detail.started_at,ended_at:detail.ended_at})}</pre></details><details><summary>模型、Skill 和准备信息</summary><pre>${pretty({config:batch.config,skill_version:raw.skill_version,preparation_runs:raw.preparation_runs,manifest:batch.manifest,snapshot:batch.snapshot})}</pre></details>`;
    }else if(state.tab==='trace'){
      const trace=await api(`/api/runs/${state.run}/trace`);panel.innerHTML=`<p class="note">通过本地 API 读取 Opik；无需前往官网。同步状态不改变本地成绩。</p><details open><summary>根轨迹与本地映射</summary><pre>${pretty(trace)}</pre></details><div id="opik-spans"></div><button id="more-spans">读取调用步骤</button>`;let cursor=null;const load=async()=>{const page=await api(`/api/runs/${state.run}/spans?limit=30${cursor?'&cursor='+encodeURIComponent(cursor):''}`);document.getElementById('opik-spans').insertAdjacentHTML('beforeend',page.rows.map(s=>`<details><summary>${esc(s.name)} · ${esc(s.type)}</summary><pre>${pretty(s)}</pre></details>`).join(''));cursor=page.next_cursor;document.getElementById('more-spans').hidden=!cursor;if(page.status==='unavailable')error(page.error);};bind('#more-spans','click',load);if(trace.status==='available')await load();else document.getElementById('more-spans').hidden=true;
    }
  }
  async function render(){
    document.getElementById('error').hidden=true;document.querySelectorAll('nav [data-view]').forEach(b=>b.classList.toggle('active',b.dataset.view===state.view));document.getElementById('title').textContent=({experiments:'实验',cases:'任务集',comparison:'逐题对照',review:'待复核',feedback:'学习反馈',learning:'学习任务',run:'运行详情'})[state.view];
    await ({experiments,cases,comparison,review,feedback,learning,run})[state.view]();
  }
  document.querySelectorAll('nav [data-view]').forEach(button=>button.addEventListener('click',()=>{state.view=button.dataset.view;render().catch(error);}));
  document.getElementById('refresh').addEventListener('click',()=>loadBatches().then(render).catch(error));
  async function init(){await loadBatches();await render();try{const value=await api('/api/opik/status');document.getElementById('opik-status').textContent='Opik：'+(value.available?'已连接':'未连接')+' · '+value.url;}catch{document.getElementById('opik-status').textContent='Opik：尚未接入，本地数据可用';}}
  init().catch(error);
  setInterval(()=>{if(state.view==='experiments'&&state.detail?.status==='running')loadBatches().then(batchDetail).catch(error);},2000);
})();
