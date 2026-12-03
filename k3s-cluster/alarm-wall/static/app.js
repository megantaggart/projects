'use strict';
const byId = id => document.getElementById(id);
const clock = new Intl.DateTimeFormat('en-GB', {timeZone: 'Europe/London', hour: '2-digit', minute: '2-digit', second: '2-digit'});
let current = null;
let filter = 'all';
let lastResponse = 0;
let busy = false;
const expanded = new Set();

function renderProblems() {
  const host = byId('problems');
  host.replaceChildren();
  if (!current) return;
  const visible = current.problems.filter(problem => filter === 'all' || problem.severity === filter);
  if (!visible.length) {
    const p = document.createElement('p'); p.className = 'empty';
    p.textContent = current.state === 'healthy' ? 'No active problems in monitored services.' : 'No problems in this filter.';
    host.append(p); return;
  }
  visible.forEach(problem => {
    const article = document.createElement('article'); article.className = 'problem'; article.dataset.severity = problem.severity;
    const button = document.createElement('button'); button.type = 'button'; button.setAttribute('aria-expanded', String(expanded.has(problem.id)));
    const badge = document.createElement('span'); badge.className = 'badge'; badge.textContent = problem.state === 'pending' ? 'Checking' : problem.severity;
    const title = document.createElement('span'); title.className = 'problem-title'; title.textContent = problem.title;
    const node = document.createElement('span'); node.className = 'problem-node'; node.textContent = problem.node;
    button.append(badge, title, node); article.append(button);
    if (expanded.has(problem.id)) {
      const details = document.createElement('div'); details.className = 'details';
      [['Host', problem.node || 'Monitoring system'], ['Source', problem.source || 'Infrastructure'],
        ['State', problem.state], ['First observed', problem.since ? new Date(problem.since * 1000).toLocaleString('en-GB', {timeZone: 'Europe/London'}) : 'Awaiting a fresh status report']].forEach(([key, value]) => {
        const p = document.createElement('p'); const strong = document.createElement('strong'); strong.textContent = key + ': '; p.append(strong, document.createTextNode(value)); details.append(p);
      });
      article.append(details);
    }
    button.addEventListener('click', () => { expanded.has(problem.id) ? expanded.delete(problem.id) : expanded.add(problem.id); renderProblems(); });
    host.append(article);
  });
}

function showDisconnected(message) {
  document.body.dataset.state = 'unknown'; document.body.classList.add('stale');
  byId('status-label').textContent = 'MONITORING CONNECTION LOST';
  byId('headline').textContent = 'Current system state is unknown';
  byId('status-description').textContent = message;
  byId('freshness').textContent = lastResponse ? 'Last response ' + Math.floor((Date.now() - lastResponse) / 1000) + ' seconds ago' : 'No monitoring response';
  byId('critical-count').textContent = '—'; byId('warning-count').textContent = '—'; byId('unknown-count').textContent = '—';
  byId('source-count').textContent = '—';
}

function render(data) {
  const safeState = data.state === 'healthy' && !data.fresh ? 'unknown' : data.state;
  current = {...data, state: safeState}; document.body.classList.remove('stale'); document.body.dataset.state = safeState;
  const headings = {healthy: ['MONITORED SERVICES HEALTHY', 'No active problems'], warning: ['ATTENTION NEEDED', 'A service needs attention'], critical: ['CRITICAL PROBLEM', 'Action is needed'], unknown: ['STATUS INCOMPLETE', 'Some system states are unknown']};
  const [label, title] = headings[safeState] || headings.unknown;
  byId('status-label').textContent = label; byId('headline').textContent = title;
  byId('status-description').textContent = data.fresh ? 'Monitoring is current. Select a problem below for details.' : 'Some status reports are missing or stale. This is not an all-clear.';
  byId('last-checked').textContent = clock.format(new Date(data.generated_at * 1000));
  byId('critical-count').textContent = data.counts.critical; byId('warning-count').textContent = data.counts.warning; byId('unknown-count').textContent = data.counts.unknown;
  byId('source-count').textContent = data.sources.fresh + ' / ' + data.sources.total;
  byId('coverage').textContent = data.hosts.length + ' hosts monitored · ' + data.coverage_note;
  byId('freshness').textContent = 'Updated just now'; renderProblems();
}

async function refresh() {
  if (busy) return;
  busy = true; byId('refresh').disabled = true;
  try {
    const response = await fetch('/api/status', {cache: 'no-store', signal: AbortSignal.timeout(7000)});
    if (!response.ok) throw new Error('Monitoring response failed');
    const data = await response.json();
    if (!data || !data.counts || !Array.isArray(data.problems) || !Number.isFinite(data.generated_at)) throw new Error('Invalid monitoring response');
    if (Math.abs(Date.now() / 1000 - data.generated_at) > 20) throw new Error('Monitoring response is stale');
    lastResponse = Date.now(); render(data);
  } catch (_error) {
    showDisconnected('The display cannot get a fresh monitoring response. Existing problems below may be out of date.');
  } finally { busy = false; byId('refresh').disabled = false; }
}

document.querySelectorAll('[data-filter]').forEach(button => button.addEventListener('click', () => {
  filter = button.dataset.filter;
  document.querySelectorAll('[data-filter]').forEach(item => item.setAttribute('aria-pressed', String(item === button)));
  renderProblems();
}));
byId('refresh').addEventListener('click', refresh);
document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
setInterval(refresh, 5000);
setInterval(() => {
  if (lastResponse && Date.now() - lastResponse > 15000) showDisconnected('No fresh monitoring response for over 15 seconds. The previous status must not be treated as current.');
  else if (lastResponse && !document.body.classList.contains('stale')) byId('freshness').textContent = 'Updated ' + Math.floor((Date.now() - lastResponse) / 1000) + ' seconds ago';
}, 1000);
refresh();
