/* The mail tab.
 *
 * Renders today.json's `mail` block. Drop into the page that already renders
 * the other tabs and call mountMail(el, today, push).
 *
 *   el    a container element
 *   today the parsed today.json
 *   push  (intent) => Promise, the same outbox LPUSH the other tabs use
 *
 * EVERY string in today.mail was written by a stranger. The block is flagged
 * `untrusted: true` for that reason, and this file never assigns innerHTML --
 * only textContent. If you edit this, keep that property; it is the last
 * thing standing between a crafted subject line and script in your page.
 *
 * If you INLINE today.json into a <script> block rather than fetching it,
 * escape "</" first. A subject line carrying a closing script tag ends the
 * block early and kills it -- the symptom is an empty tab, not an error.
 * (This very comment did it once: writing that tag out in prose is enough.)
 * Fetching today.json at runtime, as the other tabs do, avoids it entirely.
 *
 * The compose box only ASKS. It queues a mail_draft_request carrying no
 * authority; the box then texts you the literal draft and you approve it in
 * Telegram. A gate token is never published here, because the token that
 * lets you read this data is the same one that lets you write to the queue.
 */

const KIND_LABEL = {
  meeting: 'wants a time',
  reply_needed: 'needs a reply',
  deadline: 'has a deadline',
  fyi: 'fyi',
  unjudged: 'not sorted yet',
};

function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null) n.textContent = String(text);
  return n;
}

function ago(days) {
  if (days <= 0) return 'today';
  if (days === 1) return 'yesterday';
  return days + 'd ago';
}

function row(m, push) {
  const card = el('div', 'mail-row' + (m.unread ? ' is-unread' : ''));

  const head = el('div', 'mail-head');
  head.append(el('span', 'mail-from', m.from || m.addr || '(unknown)'));
  head.append(el('span', 'mail-kind k-' + m.kind, KIND_LABEL[m.kind] || m.kind));
  head.append(el('span', 'mail-age', ago(m.age_days)));
  card.append(head);

  card.append(el('div', 'mail-subject', m.subject || '(no subject)'));
  if (m.gist) card.append(el('div', 'mail-gist', m.gist));

  const acts = el('div', 'mail-acts');

  // textContent makes a hostile string safe as TEXT; it does nothing for a
  // URL, and "javascript:..." in an href is untouched by it. Built from a
  // fixed template server-side, but the renderer should not depend on that.
  if (typeof m.open === 'string' && m.open.startsWith('https://mail.google.com/')) {
    const a = el('a', 'mail-btn', 'open in gmail');
    a.href = m.open;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    acts.append(a);
  }

  // "a place for me to prompt you to write a draft"
  const reply = el('button', 'mail-btn mail-btn-go', m.drafted_at ? 'draft again' : 'reply');
  reply.onclick = () => {
    if (card.querySelector('.mail-compose')) return;
    const box = el('div', 'mail-compose');
    const ta = el('textarea');
    ta.placeholder = 'what do you want to say back? plain words — "friday 10 works, or thursday after 2"';
    const send = el('button', 'mail-btn mail-btn-go', 'write it');
    const note = el('div', 'mail-note',
      'nothing sends. it texts you the draft to approve, then puts it in your Drafts.');
    send.onclick = async () => {
      const say = ta.value.trim();
      if (!say) return;
      send.disabled = true;
      send.textContent = 'writing…';
      await push({ kind: 'mail_draft_request', h: m.h, say });
      box.replaceChildren(el('div', 'mail-note', 'check telegram — the draft is waiting on your yes.'));
    };
    box.append(ta, send, note);
    card.append(box);
    ta.focus();
  };
  acts.append(reply);

  // Only when there is something to DO that is separate from replying.
  if (m.task) {
    const t = el('button', 'mail-btn', '+ ' + m.task);
    t.onclick = async () => {
      t.disabled = true;
      await push({ kind: 'capture', body: m.task, from_mail: m.h });
      t.textContent = '✓ ' + m.task;
    };
    acts.append(t);
  }

  if (m.addr) {
    const mute = el('button', 'mail-btn mail-btn-quiet', 'never show ' + m.addr);
    mute.onclick = async () => {
      mute.disabled = true;
      await push({ kind: 'mail_mute', addr: m.addr });
      card.remove();
    };
    acts.append(mute);
  }

  card.append(acts);
  return card;
}

export function mountMail(root, today, push) {
  const mail = (today && today.mail) || { state: 'off', needs: [], fyi: [], hidden: {} };
  root.replaceChildren();

  if (mail.state === 'off') {
    root.append(el('p', 'mail-empty', 'mail isn’t connected yet.'));
    return;
  }
  if (mail.state === 'stale') {
    // A failed triage must never look like a quiet inbox (F-16).
    root.append(el('p', 'mail-warn', 'triage isn’t running: ' + (mail.note || 'unknown')));
  }

  const needs = mail.needs || [];
  if (!needs.length) {
    root.append(el('p', 'mail-empty', 'nothing waiting on you. an empty tab is a working tab.'));
  }
  needs.forEach((m) => root.append(row(m, push)));

  const fyi = mail.fyi || [];
  if (fyi.length) {
    const d = el('details', 'mail-fyi');
    d.append(el('summary', null,
      fyi.length + ' more, nothing asked of you' + (mail.more ? ' (+' + mail.more + ')' : '')));
    fyi.forEach((m) => d.append(row(m, push)));
    root.append(d);
  }

  // Always rendered, never a silent zero. This is the only answer to
  // "why didn't I see that email".
  const h = mail.hidden || {};
  const total = Object.values(h).reduce((a, b) => a + (b || 0), 0);
  const parts = Object.entries(h).filter(([, v]) => v).map(([k, v]) => v + ' ' + k.replace(/_/g, ' '));
  root.append(el('div', 'mail-hidden',
    total ? 'filtered out: ' + parts.join(', ') : 'nothing was filtered out'));
  if (mail.calendar_seen_through) {
    root.append(el('div', 'mail-hidden',
      'meeting times checked against your calendar through ' + mail.calendar_seen_through));
  }
}
