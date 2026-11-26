import {empty,headline,pill} from '../components/desk.js';
import {loadTable} from '../components/loadTable.js';
import {handle,inlineError} from '../form.js';
import {esc} from '../format.js';
import {actor,api} from '../store.js';
import {reportKinds,reportStates} from '../types.js';

function holdoutSummary(findings) {
  const score = value => typeof value === 'number' ? value.toFixed(4) : '—';
  return `<div class="holdout-summary"><h3>留验盲测</h3>
    <p>沿用拟合报告 <strong>${esc(findings.fit_report)}</strong> 的标准化与两因子模型，未按留验卷重新估计。</p>
    <dl><div><dt>留验答卷</dt><dd>${findings.count ?? '—'} 份</dd></div>
    <div><dt>平均对数似然</dt><dd><strong>${score(findings.mean_log_likelihood)}</strong></dd></div>
    <div><dt>合计对数似然</dt><dd>${score(findings.total_log_likelihood)}</dd></div>
    <div><dt>标准化</dt><dd>${esc(findings.standardization)}</dd></div></dl></div>`;
}

export async function loadingsPage(root,ctx) {
  const [reports,waves,forms] = await Promise.all([api().reports(),api().waves(),api().forms()]);
  const selected = reports.find(row=>row.id === Number(ctx.query.get('id'))) || reports[0];
  const wave = waves.find(w=>w.id === selected?.wave_id);
  const form = forms.find(f=>f.id === wave?.form_id);
  const isHoldout = selected?.kind === 'holdout';
  root.innerHTML = `${headline('负荷核校','查阅两因子正交旋转的载荷，以及留验卷沿用拟合模型得到的平均对数似然。')}
    <div class="analysis"><aside class="index"><button id="reload" type="button" class="ghost">刷新</button>
      ${reports.map(row=>`<a href="#loadings?id=${row.id}" ${row===selected?'aria-current="true"':''}>${esc(row.code)} ${pill(reportStates[row.state])} ${row.kind==='holdout'?pill('留验'):''}</a>`).join('')}</aside>
    <section>${selected ? `<article class="pad" data-report="${selected.id}">
      <div class="report-title"><h2>${esc(selected.code)} ${pill(reportKinds[selected.kind] || '拟合')}</h2>${pill(reportStates[selected.state])}</div>
      <p>${esc(wave?.title)} · ${esc(form?.edition)}</p>
      ${selected.findings && isHoldout ? holdoutSummary(selected.findings) : ''}
      ${selected.findings && !isHoldout ? loadTable(selected.findings,form?.items || []) : ''}
      ${!selected.findings ? empty('当前报告还没有载荷表。') : ''}
      ${selected.review_note ? `<blockquote>${esc(selected.review_note)}</blockquote>` : ''}
      ${selected.state === 'ready' && actor().role === 'supervisor' ? `<form id="review-form">
          <label>核校意见<input name="note" minlength="6" required></label><button type="submit">${isHoldout?'确认盲测结果':'确认负荷与反向条目'}</button>${inlineError}
        </form>` : ''}
      ${selected.state === 'approved' && !isHoldout ? '<a href="#editions">到观察表版次查阅或拟定新版</a>' : ''}
    </article>` : empty('暂无可见的因子报告。观察岗可在收卷达标后提交拟合。')}</section></div>`;
  root.querySelector('#reload').onclick=()=>ctx.refresh();
  handle(root.querySelector('#review-form'),async formElement=>{
    await api().approve(selected.id,formElement.elements.note.value);
    ctx.refresh('报告核校通过。');
  });
}
