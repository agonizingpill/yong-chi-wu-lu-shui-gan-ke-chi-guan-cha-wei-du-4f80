import {empty,headline,pill,waveOptions} from '../components/desk.js';
import {esc} from '../format.js';
import {handle,inlineError} from '../form.js';
import {api,actor} from '../store.js';
import {splitSides,waveStates} from '../types.js';

const sealLine = (side,seal) => seal
  ? `<p class="micro">${esc(splitSides[side])}已封存 ${seal.count} 份 · ${esc(seal.sealed_by)}</p>`
  : '';

export async function wavesPage(root,ctx) {
  const [waves,forms] = await Promise.all([api().waves(),api().forms()]);
  const active = waves.find(row => row.id === Number(ctx.query.get('id'))) || waves[0];
  const form = forms.find(row=>row.id === active?.form_id);
  const technician = actor().role === 'technician';
  const gate = active?.gate;
  const canPlan = technician && active && !active.split_planned
    && active.state==='collecting' && active.cohorts.every(row=>!row.collected);
  const canFit = technician && active && active.state==='collecting'
    && (active.split_planned ? !active.seals?.fit : true);
  const canHoldout = technician && active && active.split_planned && !active.seals?.holdout
    && active.state!=='analyzing' && active.state!=='validating' && active.state!=='sealed';

  root.innerHTML = `${headline('班组回收','收卷前把整堂课定到拟合或留验；两侧各自达到匿名门槛后才封存。')}
    <div class="lanes-layout"><section>
      <label class="filter">观察轮次<select id="wave-select">${waveOptions(waves,active?.id)}</select></label>
      ${active ? `<div class="lanes" aria-label="匿名观察回收进度">${active.cohorts.map(row=>`<article class="lane">
        <div><small>${esc(row.code)}</small><h2>${esc(row.label)}</h2>${row.split?pill(`${splitSides[row.split]}课组`):''}</div>
        <div class="lane-count"><strong>${row.collected ?? '—'}</strong><small>${row.collected === null?'匿名小组':`计划 ${row.planned}`}</small></div>
        ${pill(row.eligible?'达到门槛':'待补采')}
        ${row.collected === null ? '' : `<meter min="0" max="${Math.max(row.planned,row.collected)}" value="${row.collected}"></meter>`}</article>`).join('')}</div>`
        : empty('没有观察轮次。')}
    </section><aside class="pad"><h2>本轮教案</h2>
      ${form ? `<a href="#editions?id=${form.id}">${esc(form.edition)} · ${esc(form.title)}</a>` : ''}
      ${active ? `<p>${pill(waveStates[active.state])}</p>` : ''}
      ${active?.next_wave_id ? `<p><a href="#waves?id=${active.next_wave_id}">查下一轮</a></p>` : ''}
      <p>每组至少 8 份，每一侧合计至少 24 份。查阅岗看不到小组的具体回收数量。</p>
      ${gate ? `<div class="micro"><p>拟合侧：${gate.fit.eligible?'可封存':'待补齐'}（${gate.fit.missing.length?gate.fit.missing.join('、')+' 不足':`${gate.fit.total} 份`}）</p>
      <p>留验侧：${gate.holdout.eligible?'可封存':'待补齐'}（${gate.holdout.missing.length?gate.holdout.missing.join('、')+' 不足':`${gate.holdout.total} 份`}）</p></div>`:''}
      ${sealLine('fit',active?.seals?.fit)}${sealLine('holdout',active?.seals?.holdout)}
      ${canPlan ? `<form id="split-form"><h2>收卷前分组</h2><p class="micro">同一堂课的答卷不拆开，整组进入拟合或留验。</p>
        ${active.cohorts.map(row=>`<label>${esc(row.label)}<select name="split-${row.id}">
          <option value="fit">拟合</option><option value="holdout">留验</option></select></label>`).join('')}
        <button type="submit">定下拟合与留验课组</button>${inlineError}</form>` : ''}
      ${canFit ? `<form id="fit-form"><button type="submit">封存拟合侧并开算</button>${inlineError}</form>` : ''}
      ${canHoldout ? `<form id="holdout-form"><button type="submit">封存留验侧并盲测</button>${inlineError}</form>` : ''}
    </aside></div>`;
  const selector = root.querySelector('#wave-select');
  if (selector) selector.onchange = event => { location.hash = `waves?id=${event.target.value}`; };
  handle(root.querySelector('#split-form'),async formElement=>{
    const assignments=active.cohorts.map(row=>({cohort_id:row.id,side:formElement.elements[`split-${row.id}`].value}));
    await api().split(active.id,assignments);
    ctx.refresh('拟合与留验课组已定下。');
  });
  handle(root.querySelector('#fit-form'),async()=>{
    const result = await api().fit(active.id);
    ctx.flash(`${result.code} 已封存拟合侧输入并进入因子队列。`);
    location.hash = `loadings?id=${result.id}`;
  });
  handle(root.querySelector('#holdout-form'),async()=>{
    const result = await api().holdout(active.id);
    ctx.flash(`${result.code} 已封存留验侧，沿用拟合模型计分。`);
    location.hash = `loadings?id=${result.id}`;
  });
}
