/* Говорилка 2003 — table-driven chaos client.
 * Everything is rendered with <font>, <table> and a few blinking GIFs.
 * The API is the same as the VK/ICQ version; only the interface went feral.
 */
import { api } from './api.js';

const q = (id) => document.getElementById(id);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/* ------------------------------------------------------------------ helpers */
function h(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key === 'html') node.innerHTML = value;
    else if (key === 'dataset') Object.assign(node.dataset, value);
    else if (key === 'style' && typeof value === 'object') Object.assign(node.style, value);
    else if (key.startsWith('on') && typeof value === 'function') node.addEventListener(key.slice(2).toLowerCase(), value);
    else if (value === true) node.setAttribute(key, '');
    else node.setAttribute(key, value);
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function fontText(text, face, size, color, bold = false) {
  const props = { size: String(size), color: color || undefined };
  // Tahoma/Courier follow the chosen interface font (see style.css).
  if (face === 'Tahoma') props.style = { fontFamily: 'var(--font-ui)' };
  else if (face === 'Courier New') props.style = { fontFamily: 'var(--font-mono)' };
  else props.face = face;
  const font = h('font', props, String(text));
  if (bold) {
    const b = h('b', {}, String(text));
    font.replaceChildren(b);
  }
  return font;
}

const T = (text, size = 2, color = '', face = 'Tahoma', bold = false) => fontText(text, face, size, color, bold);
const MONO = (text, size = 1, color = '#555555') => fontText(text, 'Courier New', size, color);
const RED = (text, size = 2, bold = true) => fontText(text, 'Tahoma', size, '#7A0C12', bold);

function initials(name) {
  return String(name || '?').trim().split(/\s+/).slice(0, 2).map((p) => (p[0] || '').toUpperCase()).join('') || '?';
}

function avatar(user = {}, small = false) {
  const node = h('div', { class: `avatar ${small ? 'avatar--sm' : ''}`.trim() });
  if (user.avatar) {
    node.append(h('img', { src: `/media/${user.avatar}`, alt: user.displayName || user.username || 'аватар' }));
  } else {
    node.append(initials(user.displayName || user.username));
  }
  node.style.background = user.avatarColor || '#7A0C12';
  return node;
}

function avatarLarge(user = {}) {
  const node = avatar(user);
  node.classList.add('avatar--xl');
  return node;
}

function profileLink(username, ...children) {
  return h('a', { class: 'profile-link', href: `#/profile/${encodeURIComponent(username || '')}` }, ...children);
}

function fmtTime(ts) {
  return new Date(ts * 1000).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
}
function fmtDay(ts) {
  return new Date(ts * 1000).toLocaleDateString('ru-RU', { day: 'numeric', month: 'long' });
}
function humanSize(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return `${n} Б`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} КБ`;
  return `${(n / 1024 / 1024).toFixed(1)} МБ`;
}

const STATUS_LABEL = { online: 'В сети', away: 'Отошёл', dnd: 'Не беспокоить', invisible: 'Невидимка', offline: 'Не в сети' };

let audioContext = null;
function playPing() {
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return;
    audioContext = audioContext || new Ctx();
    if (audioContext.state === 'suspended') audioContext.resume();
    const start = audioContext.currentTime;
    [[880, 0, .09], [660, .1, .13]].forEach(([freq, delay, dur]) => {
      const osc = audioContext.createOscillator();
      const gain = audioContext.createGain();
      osc.type = 'square';
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(.0001, start + delay);
      gain.gain.exponentialRampToValueAtTime(.04, start + delay + .012);
      gain.gain.exponentialRampToValueAtTime(.0001, start + delay + dur);
      osc.connect(gain).connect(audioContext.destination);
      osc.start(start + delay);
      osc.stop(start + delay + dur + .03);
    });
  } catch { /* sound is optional */ }
}

function toast(message, title = '') {
  const box = q('toasts');
  if (!box) return;
  const node = h('div', { class: 'toast' }, title ? h('strong', {}, title) : null, h('span', {}, String(message)));
  box.append(node);
  setTimeout(() => { node.style.opacity = '0'; node.style.transform = 'translateY(6px)'; }, 4000);
  setTimeout(() => node.remove(), 4300);
}

function openModal(title, content) {
  const backdrop = q('modalBackdrop');
  const box = q('modalBox');
  if (!backdrop || !box) return;
  const close = h('span', { class: 'win-buttons', onClick: closeModal }, fontText('X', 'Webdings', 3));
  box.replaceChildren(
    h('tr', {}, h('td', { class: 'win-titlebar' }, T(title, 2, '#FAF5E1', 'Tahoma', true), close)),
    h('tr', {}, h('td', { class: 'modal__body' }, content)),
  );
  backdrop.hidden = false;
  setTimeout(() => box.querySelector('input, textarea, button')?.focus(), 40);
}
function closeModal() {
  const backdrop = q('modalBackdrop');
  const box = q('modalBox');
  if (backdrop) backdrop.hidden = true;
  if (box) box.replaceChildren();
}
document.addEventListener('click', (event) => {
  const backdrop = q('modalBackdrop');
  if (backdrop && !backdrop.hidden && event.target === backdrop) closeModal();
});

function confirmBox(title, message, onOk) {
  openModal(title, h('div', {},
    h('p', {}, T(message, 2)),
    h('div', { class: 'modal__actions' },
      h('button', { class: 'retro-btn retro-btn--small', type: 'button', onClick: closeModal }, T('ОТМЕНА', 1)),
      h('button', {
        class: 'retro-btn retro-btn--red', type: 'button',
        onClick: () => { closeModal(); onOk(); },
      }, T('ДА', 1, '#FAF5E1', 'Tahoma', true)),
    ),
  ));
}

/* Stickers: a message body of the form [[sticker:name.png]] renders as art. */
const STICKER_RE = /^\[\[sticker:([a-z0-9-]+\.(?:png|gif|webp))\]\]$/;
const stickerSet = { loaded: false, list: [] };

function stickerName(body) {
  const match = STICKER_RE.exec(String(body || '').trim());
  return match ? match[1] : null;
}

function appendMessageBody(parent, body) {
  const name = stickerName(body);
  if (name) {
    parent.append(h('img', { class: 'sticker', src: `/stickers/${name}`, alt: 'стикер' }));
    return;
  }
  appendRichText(parent, body);
}

async function loadStickerSet() {
  if (stickerSet.loaded) return stickerSet.list;
  try {
    const response = await fetch('/stickers/index.json');
    const data = await response.json();
    stickerSet.list = data.stickers || [];
  } catch { stickerSet.list = []; }
  stickerSet.loaded = true;
  return stickerSet.list;
}

async function buildStickerPanel(panel, send) {
  if (!panel) return;
  const list = await loadStickerSet();
  panel.replaceChildren();
  const grid = h('div', { class: 'sticker-panel__grid' });
  for (const sticker of list) {
    grid.append(h('button', {
      type: 'button', title: sticker.title,
      onClick: () => { send(sticker.file); panel.hidden = true; },
    }, h('img', { src: `/stickers/${sticker.file}`, alt: sticker.title, loading: 'lazy' })));
  }
  if (!list.length) grid.append(T('Стикеры не загрузились.', 1, '#777777'));
  panel.append(grid);
}

/* Rich text: ordinary text plus blinking smiley GIFs. */
function appendRichText(parent, text) {
  const value = String(text || '');
  const pattern = /:-?\)|:\(|:D|;\)|:P/g;
  let last = 0;
  let match;
  while ((match = pattern.exec(value))) {
    if (match.index > last) parent.append(document.createTextNode(value.slice(last, match.index)));
    parent.append(h('img', { src: '/gif/smile.gif', width: '20', height: '20', alt: match[0], title: match[0] }));
    last = match.index + match[0].length;
  }
  if (last < value.length) parent.append(document.createTextNode(value.slice(last)));
}

/* ------------------------------------------------------------------- state */
const state = {
  me: null,
  chats: [],
  lobbyId: null,
  after: 0,
  rendered: new Set(),
  chatPollAbort: null,
  chatsPollAbort: null,
  dmPollAbort: null,
  dmChatId: null,
  dmAfter: 0,
  dmRendered: new Set(),
  view: 'home',
  publicSlug: null,
  profileUsername: null,
  bubblesTimer: null,
  geoNewsLoaded: false,
  feedMode: 'all',
  albumUser: null,
  albumId: null,
  publicsCache: [],
  soundOn: localStorage.getItem('svyaz.sound') !== 'off',
  visitors: 0,
  timers: [],
  lastMessageIds: new Map(),
  bootstrapped: false,
};

/* -------------------------------------------------------------------- auth */
const authScreen = q('authScreen');
const appScreen = q('appScreen');
let authMode = 'login';

function setAuthMode(mode) {
  authMode = mode;
  document.querySelectorAll('[data-auth-tab]').forEach((tab) => {
    tab.classList.toggle('is-active', tab.dataset.authTab === mode);
  });
  q('displayRow').hidden = mode !== 'register';
  q('authSubmit').firstChild.textContent = mode === 'register' ? 'СОЗДАТЬ АККАУНТ >>' : 'ВОЙТИ В СИСТЕМУ >>';
  q('authError').querySelector('font').textContent = '';
}

async function submitAuth(event) {
  event.preventDefault();
  const form = new FormData(q('authForm'));
  const payload = {
    username: String(form.get('username') || '').trim(),
    password: String(form.get('password') || ''),
  };
  if (!payload.username || !payload.password) {
    q('authError').querySelector('font').textContent = 'Заполните логин и пароль';
    return;
  }
  if (authMode === 'register') payload.displayName = String(form.get('displayName') || '').trim() || payload.username;
  q('authSubmit').disabled = true;
  try {
    const data = await api(authMode === 'login' ? '/api/login' : '/api/register', { method: 'POST', body: payload });
    q('authForm').reset();
    enterApp(data.user, data.chats);
  } catch (error) {
    q('authError').querySelector('font').textContent = error.message;
  } finally {
    q('authSubmit').disabled = false;
  }
}

function openPasswordReset() {
  openModal('СБОРОК ПАРОЛЯ', h('form', {},
    h('label', { class: 'modal__field' }, T('Логин:', 2), h('input', { name: 'username', maxlength: '24', required: true })),
    h('label', { class: 'modal__field' }, T('Как зовут:', 2), h('input', { name: 'displayName', maxlength: '40', required: true })),
    h('label', { class: 'modal__field' }, T('Новый пароль:', 2), h('input', { name: 'newPassword', type: 'password', maxlength: '200', required: true })),
    h('div', { class: 'modal__actions' },
      h('button', { type: 'button', class: 'retro-btn retro-btn--small', onClick: closeModal }, T('ОТМЕНА', 1)),
      h('button', { type: 'submit', class: 'retro-btn retro-btn--red' }, T('СБРОСИТЬ', 1, '#FAF5E1', 'Tahoma', true))),
  ));
  q('modalBox').querySelector('form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const form = new FormData(event.target);
    const payload = {
      username: String(form.get('username') || '').trim(),
      displayName: String(form.get('displayName') || '').trim(),
      newPassword: String(form.get('newPassword') || ''),
    };
    try {
      const data = await api('/api/password-reset', { method: 'POST', body: payload });
      closeModal();
      toast(data.message || 'Пароль изменён');
    } catch (error) { toast(error.message); }
  });
}

function showAuth() {
  state.me = null;
  stopAll();
  appScreen.hidden = true;
  authScreen.hidden = false;
  setAuthMode('login');
}

async function logout() {
  try { await api('/api/logout', { method: 'POST' }); } catch { /* ignore */ }
  location.reload();
}

/* ------------------------------------------------------------------- shell */
function renderMe() {
  const me = state.me;
  if (!me) return;
  q('meAvatar').replaceChildren(profileLink(me.username, avatar(me)));
  q('meName').replaceChildren(profileLink(me.username, T(me.displayName, 2, '', 'Tahoma', true)));
  q('meHandle').replaceChildren(profileLink(me.username, `@${me.username}`));
  q('meDot').className = `status-dot status-dot--${me.status}`;
  q('meStatusLabel').textContent = me.statusText ? `${STATUS_LABEL[me.status]} · ${me.statusText}` : STATUS_LABEL[me.status];
  q('statusSelect').value = me.chosenStatus || me.status;
  q('statusText').value = me.statusText || '';
}

function renderOnline(target, users, meId) {
  if (!target) return;
  target.replaceChildren();
  const online = users.filter((user) => user.online && user.id !== meId);
  if (!online.length) {
    target.append(T('никого нет...', 1, '#777777'));
    return;
  }
  for (const user of online.slice(0, 24)) {
    target.append(h('div', { class: 'online-row' },
      h('span', { class: `status-dot status-dot--${user.status}` }),
      h('span', { class: 'online-row__name' }, profileLink(user.username, T(user.displayName, 2, '#7A0C12'))),
      h('div', { class: 'online-row__status' }, `${STATUS_LABEL[user.status]}${user.statusText ? ` · ${user.statusText}` : ''}`),
    ));
  }
}

async function refreshUsers() {
  try {
    const data = await api('/api/users');
    renderOnline(q('homeOnline'), data.users, state.me.id);
    renderOnline(q('sideOnline'), data.users, state.me.id);
    renderOnline(q('chatOnline'), data.users, state.me.id);
  } catch { /* best effort */ }
}

function renderVisitorCount(count, today) {
  state.visitors = count;
  const digits = String(count).padStart(7, '0').slice(-7).split('');
  q('odometer').replaceChildren(...digits.map((d) => h('span', {}, d)));
  q('visitorNumber').textContent = String(count);
  q('todayVisits').textContent = String(today || 0);
}

function bumpVisits() {
  api('/api/visits', { method: 'POST' })
    .then((data) => renderVisitorCount(data.count, data.today))
    .catch(() => {});
}

/* ------------------------------------------------------------------ routing */
const VIEW_IDS = ['home', 'chat', 'wall', 'profile', 'albums', 'album', 'notifications', 'feed', 'publics', 'public', 'guestbook', 'cassette', 'people'];

function route() {
  const raw = location.hash.replace(/^#\/?/, '');
  const parts = raw.split('/');
  let view = VIEW_IDS.includes(parts[0]) ? parts[0] : 'home';
  state.publicSlug = view === 'public' ? (parts[1] || null) : null;
  state.profileUsername = view === 'profile' ? (parts[1] ? decodeURIComponent(parts[1]) : null) : null;
  state.albumUser = view === 'albums' ? (parts[1] ? decodeURIComponent(parts[1]) : null) : null;
  state.albumId = view === 'album' ? (parts[1] || null) : null;
  state.view = view;
  if (view !== 'profile') document.title = 'Говорилка 2003 :: welcome back :: главная';
  VIEW_IDS.forEach((name) => {
    const node = q(`view-${name}`);
    if (node) node.hidden = name !== view;
  });

  if (view === 'home') loadHome();
  if (view === 'chat') openLobby();
  if (view === 'wall') loadWall();
  if (view === 'profile') loadProfile(state.profileUsername);
  if (view === 'notifications') loadNotifications();
  if (view === 'albums') loadAlbums(state.albumUser);
  if (view === 'album' && state.albumId) loadAlbum(state.albumId);
  if (view === 'feed') loadFeed();
  if (view === 'publics') loadPublics();
  if (view === 'public' && state.publicSlug) loadPublic(state.publicSlug);
  if (view === 'guestbook') loadGuestbook();
  if (view === 'cassette') openMusicView();
  if (view === 'people') loadPeople();
  if (view !== 'chat' && view !== 'people') stopChatPoll();
  if (view !== 'people') stopDmPoll();
  if (view !== 'profile') stopBubbles();
}

/* ------------------------------------------------------------------- chats */
function renderChatList() {
  const box = q('chatList');
  if (!box) return;
  box.replaceChildren();
  const chats = [...state.chats].sort((a, b) =>
    (b.lastMessage?.createdAt || b.createdAt || 0) - (a.lastMessage?.createdAt || a.createdAt || 0));
  if (!chats.length) {
    box.append(T('Пока нет чатов.', 1, '#777777'));
    return;
  }
  for (const chat of chats.slice(0, 20)) {
    const last = chat.lastMessage?.preview || 'Нет сообщений';
    const row = h('button', {
      class: 'chat-row', type: 'button',
      onClick: () => {
        if (chat.code === 'LOBBY') location.hash = '#/chat';
        else openDmChat(chat.id);
      },
    },
    h('span', { class: 'chat-row__title' }, T(`${chat.kind === 'room' ? '# ' : ''}${chat.title}${chat.unread ? ` (${chat.unread})` : ''}`, 1, '#7A0C12', 'Tahoma', true)),
    h('span', { class: 'chat-row__preview' }, last.slice(0, 48)),
    );
    box.append(row);
  }
  let changed = false;
  for (const chat of chats) {
    const id = chat.lastMessage?.id || 0;
    if (state.bootstrapped && id > (state.lastMessageIds.get(chat.id) || 0) && chat.code !== 'LOBBY') changed = true;
  }
  state.lastMessageIds = new Map(chats.map((c) => [c.id, c.lastMessage?.id || 0]));
  state.bootstrapped = true;
  if (changed && state.soundOn) playPing();
}

function setChats(chats) {
  state.chats = chats || [];
  const lobby = state.chats.find((c) => c.code === 'LOBBY');
  if (lobby) state.lobbyId = lobby.id;
  renderChatList();
  if (state.view === 'chat' || state.view === 'people') renderOnline(q('chatOnline'), allUsers(), state.me?.id);
}

let cachedUsers = [];
function allUsers() {
  return cachedUsers;
}
async function refreshUsersOnce() {
  try {
    const data = await api('/api/users');
    cachedUsers = data.users;
    renderOnline(q('homeOnline'), cachedUsers, state.me.id);
    renderOnline(q('sideOnline'), cachedUsers, state.me.id);
    renderOnline(q('chatOnline'), cachedUsers, state.me.id);
  } catch { /* ignore */ }
}

function canManageMessage(message) {
  if (!state.me) return false;
  return message.userId === state.me.id || !!state.me.canModerate;
}

function makeMsgActions(message, onChanged) {
  if (!canManageMessage(message) || message.kind === 'system' || message.deleted) return null;
  const wrap = h('span', { class: 'msg__actions' });
  if (message.kind === 'text') {
    wrap.append(h('button', {
      type: 'button', class: 'msg-action', title: 'Редактировать',
      onClick: () => editChatMessage(message, onChanged),
    }, 'ред.'));
  }
  wrap.append(h('button', {
    type: 'button', class: 'msg-action msg-action--del', title: 'Удалить',
    onClick: () => deleteChatMessage(message, onChanged),
  }, 'удал.'));
  return wrap;
}

async function editChatMessage(message, onChanged) {
  const next = window.prompt('Редактировать сообщение:', message.body || '');
  if (next === null) return;
  const body = next.trim();
  if (!body) return toast('Сообщение пустое');
  try {
    const data = await api(`/api/chats/${message.chatId}/messages/${message.id}`, { method: 'PATCH', body: { body } });
    if (onChanged) onChanged(data.message);
    toast('Сообщение изменено');
  } catch (error) { toast(error.message); }
}

async function deleteChatMessage(message, onChanged) {
  if (!window.confirm('Удалить сообщение?')) return;
  try {
    const data = await api(`/api/chats/${message.chatId}/messages/${message.id}`, { method: 'DELETE' });
    if (onChanged) onChanged(data.message);
    toast('Сообщение удалено');
  } catch (error) { toast(error.message); }
}

function renderMessageNode(message, rendered, onChanged) {
  if (message.kind === 'system') {
    return h('div', { class: 'msg msg--system', dataset: { mid: String(message.id) } }, T(`*** ${message.body} ***`, 1, '#7A0C12', 'Times New Roman'));
  }
  const own = message.userId === state.me.id;
  const row = h('div', { class: `msg ${own ? 'msg--own' : ''}`, dataset: { mid: String(message.id) } });
  if (!own) row.append(avatar(message.author, true));
  const stack = h('div', {});
  if (!own) stack.append(h('div', { class: 'msg__author' }, T(message.author.displayName, 1, '#7A0C12', 'Tahoma', true)));
  const bubble = h('div', { class: `msg__bubble ${message.deleted ? 'msg__bubble--deleted' : ''}` });
  if (message.deleted) {
    bubble.append(h('i', {}, T('сообщение удалено', 2, '#777777', 'Tahoma')));
  } else {
    appendMessageBody(bubble, message.body);
    if (message.file) {
      const mime = message.file.mime || '';
      if (mime.startsWith('image/')) {
        bubble.append(h('br'), h('img', { class: 'file-img', src: `/api/files/${message.file.id}`, alt: message.file.name }));
      }
      bubble.append(h('br'), h('a', {
        href: `/api/files/${message.file.id}`, target: '_blank', rel: 'noopener',
      }, T(`файл: ${message.file.name} (${humanSize(message.file.size)})`, 1, '#7A0C12', 'Tahoma')));
    }
  }
  const meta = h('div', { class: 'msg__meta' }, `${fmtTime(message.createdAt)}${message.editedAt && !message.deleted ? ' (ред.)' : ''}${own && message.read ? ' ✓✓' : ''}${message.pending ? ' · отправляется…' : ''}`);
  const actions = message.pending ? null : makeMsgActions(message, onChanged);
  if (actions) meta.append(' ', actions);
  stack.append(bubble, meta);
  row.append(stack);
  return row;
}

function upsertChatMessage(message, container, rendered, afterRef) {
  const onChanged = (updated) => upsertChatMessage(updated, container, rendered, afterRef);
  const node = renderMessageNode(message, rendered, onChanged);
  const existing = container.querySelector(`[data-mid="${CSS.escape(String(message.id))}"]`);
  if (existing) {
    existing.replaceWith(node);
  } else {
    container.append(node);
  }
  rendered.add(message.id);
  afterRef.value = Math.max(afterRef.value, message.id);
  container.scrollTop = container.scrollHeight;
  return !existing && message.userId !== state.me.id;
}

function addChatMessage(message, container, rendered, afterRef) {
  return upsertChatMessage(message, container, rendered, afterRef);
}

async function openLobby() {
  if (!state.lobbyId) await refreshChats();
  if (!state.lobbyId) return;
  q('messages').replaceChildren();
  state.rendered.clear();
  state.after = 0;
  const afterRef = { value: 0 };
  try {
    const data = await api(`/api/chats/${state.lobbyId}/messages?limit=60`);
    for (const message of data.messages) addChatMessage(message, q('messages'), state.rendered, afterRef);
    state.after = afterRef.value;
  } catch (error) {
    if (error.status === 401) return showAuth();
    toast(error.message);
  }
  startChatPoll();
}

function startChatPoll() {
  stopChatPoll();
  if (!state.lobbyId) return;
  const controller = new AbortController();
  state.chatPollAbort = controller;
  chatPollLoop(controller.signal);
}
function stopChatPoll() {
  if (state.chatPollAbort) state.chatPollAbort.abort();
  state.chatPollAbort = null;
}

async function chatPollLoop(signal) {
  while (!signal.aborted && state.me) {
    try {
      const params = new URLSearchParams({
        chatId: String(state.lobbyId), after: String(state.after), wait: '25',
      });
      const data = await api(`/api/poll?${params}`, { signal });
      if (signal.aborted) return;
      setChats(data.chats);
      const afterRef = { value: state.after };
      let incoming = false;
      for (const message of data.messages) {
        if (addChatMessage(message, q('messages'), state.rendered, afterRef)) incoming = true;
      }
      state.after = afterRef.value;
      if (incoming && state.soundOn) playPing();
      q('typingLine').textContent = data.typing.length ? `${data.typing.join(', ')} печатают...` : '';
      refreshUsersOnce();
    } catch (error) {
      if (signal.aborted || error.name === 'AbortError') return;
      if (error.status === 401) return showAuth();
      await sleep(2500);
    }
  }
}

/* Show the message at once, then swap it for the server copy. */
async function sendOptimisticMessage(chatId, body, container, rendered, getAfter, setAfter) {
  const temp = {
    id: `tmp-${Date.now()}-${Math.random().toString(36).slice(2)}`,
    chatId, userId: state.me.id, author: state.me,
    kind: 'text', body, createdAt: Date.now() / 1000, pending: true,
  };
  const node = renderMessageNode(temp, rendered, null);
  container.append(node);
  container.scrollTop = container.scrollHeight;
  try {
    const data = await api(`/api/chats/${chatId}/messages`, { method: 'POST', body: { body } });
    node.remove();
    const afterRef = { value: getAfter() };
    addChatMessage(data.message, container, rendered, afterRef);
    setAfter(afterRef.value);
  } catch (error) {
    node.remove();
    throw error;
  }
}

async function sendLobbyMessage() {
  const input = q('messageInput');
  const body = input.value.trim();
  if (!body || !state.lobbyId) return;
  input.value = '';
  q('sendBtn').disabled = true;
  try {
    await sendOptimisticMessage(
      state.lobbyId, body, q('messages'), state.rendered,
      () => state.after, (value) => { state.after = value; },
    );
  } catch (error) {
    input.value = body;
    toast(error.message);
  } finally {
    q('sendBtn').disabled = !input.value.trim();
  }
}

async function sendSticker(chatId, file, dm = false) {
  if (!chatId || !file) return;
  try {
    const data = await api(`/api/chats/${chatId}/messages`, {
      method: 'POST', body: { body: `[[sticker:${file}]]` },
    });
    const container = dm ? q('dmMessages') : q('messages');
    const rendered = dm ? state.dmRendered : state.rendered;
    const afterRef = { value: dm ? state.dmAfter : state.after };
    addChatMessage(data.message, container, rendered, afterRef);
    if (dm) state.dmAfter = afterRef.value; else state.after = afterRef.value;
  } catch (error) { toast(error.message); }
}

async function uploadChatFile(file) {
  if (!file || !state.lobbyId) return;
  if (file.size > 50 * 1024 * 1024) return toast('Файл больше 50 МБ');
  toast(`Отправляю «${file.name}»...`);
  try {
    const data = await api(`/api/chats/${state.lobbyId}/upload?name=${encodeURIComponent(file.name)}`, {
      method: 'POST', raw: file, headers: { 'Content-Type': file.type || 'application/octet-stream' },
    });
    const afterRef = { value: state.after };
    addChatMessage(data.message, q('messages'), state.rendered, afterRef);
    state.after = afterRef.value;
  } catch (error) {
    toast(error.message);
  }
}

/* -------------------------------------------------------------- rooms / DM */
function openCreateRoom() {
  openModal('НОВАЯ КОМНАТА', h('form', {},
    h('p', {}, T('Комната — общий чат. Код отправьте друзьям.', 2)),
    h('label', { class: 'modal__field' }, T('Название:', 2), h('input', { name: 'title', maxlength: '60', required: true })),
    h('div', { class: 'modal__actions' },
      h('button', { type: 'button', class: 'retro-btn retro-btn--small', onClick: closeModal }, T('ОТМЕНА', 1)),
      h('button', { type: 'submit', class: 'retro-btn retro-btn--red' }, T('СОЗДАТЬ', 1, '#FAF5E1', 'Tahoma', true))),
  ));
  q('modalBox').querySelector('form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const title = String(new FormData(event.target).get('title') || '').trim();
    try {
      const data = await api('/api/chats', { method: 'POST', body: { title } });
      closeModal();
      await refreshChats();
      openDmChat(data.chat.id);
      toast(`Комната создана. Код: ${data.chat.code}`, 'СИСТЕМА');
    } catch (error) { toast(error.message); }
  });
}

function openJoinRoom() {
  openModal('ВХОД ПО КОДУ', h('form', {},
    h('p', {}, T('Введите код, присланный создателем комнаты.', 2)),
    h('label', { class: 'modal__field' }, T('Код:', 2), h('input', { name: 'code', maxlength: '12', required: true, style: { textTransform: 'uppercase', letterSpacing: '.2em' } })),
    h('div', { class: 'modal__actions' },
      h('button', { type: 'button', class: 'retro-btn retro-btn--small', onClick: closeModal }, T('ОТМЕНА', 1)),
      h('button', { type: 'submit', class: 'retro-btn retro-btn--red' }, T('ВОЙТИ', 1, '#FAF5E1', 'Tahoma', true))),
  ));
  q('modalBox').querySelector('form').addEventListener('submit', async (event) => {
    event.preventDefault();
    const code = String(new FormData(event.target).get('code') || '').trim();
    try {
      const data = await api('/api/chats/join', { method: 'POST', body: { code } });
      closeModal();
      await refreshChats();
      openDmChat(data.chat.id);
      toast(data.joined ? 'Вы вошли в комнату' : 'Вы уже в этой комнате');
    } catch (error) { toast(error.message); }
  });
}

async function startDm(userId) {
  try {
    const data = await api('/api/chats/dm', { method: 'POST', body: { userId } });
    await refreshChats();
    openDmChat(data.chat.id);
  } catch (error) { toast(error.message); }
}

async function openDmChat(chatId) {
  const chat = state.chats.find((c) => c.id === chatId);
  if (!chat) return;
  state.dmChatId = chatId;
  state.dmAfter = 0;
  state.dmRendered.clear();
  q('dmTitle').textContent = chat.kind === 'room' ? `# ${chat.title}` : chat.title;
  q('dmView').hidden = false;
  q('peopleList').hidden = true;
  q('dmMessages').replaceChildren();
  // admin actions for room
  const head = q('dmTitle').parentElement;
  head.querySelectorAll('.dm-admin').forEach(n=>n.remove());
  if (chat.kind === 'room' && canManageChat(chat)) {
    head.append(' ', h('button', {type:'button', class:'msg-action dm-admin', onClick: async ()=>{
      const title = window.prompt('Новое название комнаты:', chat.title || '');
      if (title === null) return;
      try { await api(`/api/chats/${chat.id}`, { method:'PATCH', body:{ title: title.trim() } }); await refreshChats(); const c=state.chats.find(x=>x.id===chat.id); if(c) q('dmTitle').textContent = `# ${c.title}`; toast('Комната переименована'); }
      catch(err){ toast(err.message); }
    }}, 'ред.назв.'), h('button', {type:'button', class:'msg-action msg-action--del dm-admin', onClick: async ()=>{
      if (!window.confirm(`Удалить комнату "${chat.title}"?`)) return;
      try { await api(`/api/chats/${chat.id}`, { method:'DELETE' }); state.dmChatId=null; stopDmPoll(); q('dmView').hidden=true; q('peopleList').hidden=false; await refreshChats(); renderPeople(); toast('Комната удалена'); }
      catch(err){ toast(err.message); }
    }}, 'удалить чат'));
  }
  const afterRef = { value: 0 };
  try {
    const data = await api(`/api/chats/${chatId}/messages?limit=60`);
    for (const message of data.messages) addChatMessage(message, q('dmMessages'), state.dmRendered, afterRef);
    state.dmAfter = afterRef.value;
  } catch (error) { toast(error.message); }
  startDmPoll();
}

function startDmPoll() {
  stopDmPoll();
  if (!state.dmChatId) return;
  const controller = new AbortController();
  state.dmPollAbort = controller;
  dmPollLoop(controller.signal);
}
function stopDmPoll() {
  if (state.dmPollAbort) state.dmPollAbort.abort();
  state.dmPollAbort = null;
}

async function dmPollLoop(signal) {
  while (!signal.aborted && state.me && state.dmChatId) {
    try {
      const params = new URLSearchParams({
        chatId: String(state.dmChatId), after: String(state.dmAfter), wait: '25',
      });
      const data = await api(`/api/poll?${params}`, { signal });
      if (signal.aborted) return;
      setChats(data.chats);
      const afterRef = { value: state.dmAfter };
      let incoming = false;
      for (const message of data.messages) {
        if (addChatMessage(message, q('dmMessages'), state.dmRendered, afterRef)) incoming = true;
      }
      state.dmAfter = afterRef.value;
      if (incoming && state.soundOn) playPing();
    } catch (error) {
      if (signal.aborted || error.name === 'AbortError') return;
      if (error.status === 401) return showAuth();
      await sleep(2500);
    }
  }
}

async function sendDmMessage() {
  const input = q('dmInput');
  const body = input.value.trim();
  if (!body || !state.dmChatId) return;
  input.value = '';
  try {
    await sendOptimisticMessage(
      state.dmChatId, body, q('dmMessages'), state.dmRendered,
      () => state.dmAfter, (value) => { state.dmAfter = value; },
    );
  } catch (error) {
    input.value = body;
    toast(error.message);
  }
}

async function loadPeople(term = '') {
  try {
    const data = await api(`/api/users?q=${encodeURIComponent(term)}`);
    const list = q('peopleList');
    list.replaceChildren();
    q('peopleList').hidden = false;
    for (const user of data.users) {
      const role = user.role && user.role !== 'user' ? ` [${user.roleLabel || user.role}]` : '';
      const row = h('div', { class: 'online-row' },
        profileLink(user.username, avatar(user, true)),
        h('span', { class: 'online-row__name' }, profileLink(user.username, T(`${user.displayName} @${user.username}${role}`, 1, '#7A0C12'))),
        h('span', {}, ' '),
        h('button', { class: 'retro-btn retro-btn--small', type: 'button', onClick: () => startDm(user.id) }, T('НАПИСАТЬ', 1)),
        ' ',
        h('button', { class: 'retro-btn retro-btn--small', type: 'button', onClick: () => { location.hash = `#/profile/${encodeURIComponent(user.username)}`; } }, T('СТРАНИЦА', 1)),
      );
      if (state.me?.canManageRoles && user.id !== state.me.id) {
        const sel = h('select', { class: 'role-select', title: 'Роль' },
          ...['user','moderator','admin','owner'].map(r => h('option', { value:r, selected: user.role===r }, r))
        );
        sel.addEventListener('change', async () => {
          try {
            await api(`/api/admin/users/${user.id}/role`, { method:'POST', body:{ role: sel.value } });
            toast('Роль обновлена');
            loadPeople(q('peopleSearch')?.value || '');
          } catch (err) { toast(err.message); }
        });
        row.append(' ', sel);
      }
      list.append(row);
    }
    if (!data.users.length) list.append(T('Никого не нашли.', 1, '#777777'));
  } catch (error) { toast(error.message); }
}

/* -------------------------------------------------------------- image data */
async function uploadImage(file) {
  if (!file) return null;
  if (file.size > 10 * 1024 * 1024) {
    toast('Картинка больше 10 МБ');
    return null;
  }
  try {
    const data = await api('/api/media', {
      method: 'POST', raw: file, headers: { 'Content-Type': file.type || 'image/png' },
    });
    return data.name;
  } catch (error) {
    toast(error.message);
    return null;
  }
}

/* ------------------------------------------------------------------ home */
async function loadHome() {
  bumpVisits();
  refreshUsersOnce();
  try {
    const data = await api('/api/feed');
    const box = q('homeFeed');
    box.replaceChildren();
    for (const post of data.posts.slice(0, 5)) {
      box.append(h('div', { class: 'comment' },
        h('b', {}, T(post.title || 'Без заголовка', 1, '#7A0C12')),
        h('div', {}, MONO(post.body.slice(0, 90))),
      ));
    }
    if (!data.posts.length) box.append(T('Пока тишина. Пости в щитпостинг.', 1, '#777777'));
  } catch { /* ignore */ }
}

/* ------------------------------------------------------------------ wall */
async function loadWall() {
  try {
    const data = await api('/api/wall');
    const box = q('wallPosts');
    box.replaceChildren();
    for (const post of data.posts) box.append(renderPost(post, 'wall'));
    if (!data.posts.length) box.append(T('На стене пока пусто. Напиши первую запись.', 2, '#777777'));
  } catch (error) { toast(error.message); }
}

/* --------------------------------------------------------------- profile */
function statCell(label, value) {
  return h('td', { class: 'profile-stat' },
    h('div', { class: 'profile-stat__value' }, T(String(value), 4, '#7A0C12', 'Impact, Arial Black')),
    h('div', { class: 'profile-stat__label' }, T(label, 1, '#555555')),
  );
}

function friendActionButton(data) {
  const username = data.user.username;
  const act = async (path) => {
    try {
      await api(path, { method: 'POST', body: { username } });
      loadProfile(username);
    } catch (error) { toast(error.message); }
  };
  const btn = (label, path, red = false) => h('button', {
    class: `retro-btn retro-btn--small${red ? ' retro-btn--red' : ''}`, type: 'button',
    onClick: () => act(path),
  }, T(label, 1, red ? '#FAF5E1' : '', 'Tahoma', red));
  if (data.friendship === 'friends') {
    return h('span', { class: 'friend-actions' },
      h('span', { class: 'public-role-badge' }, T(' ВЫ ДРУЗЬЯ ', 1, '#FAF5E1')),
      btn('УДАЛИТЬ ИЗ ДРУЗЕЙ', '/api/friends/remove'));
  }
  if (data.friendship === 'outgoing') {
    return h('span', { class: 'friend-actions' },
      h('span', { class: 'public-role-badge' }, T(' ЗАЯВКА ОТПРАВЛЕНА ', 1, '#FAF5E1')),
      btn('ОТМЕНА', '/api/friends/remove'));
  }
  if (data.friendship === 'incoming') {
    return h('span', { class: 'friend-actions' },
      btn('ПРИНЯТЬ В ДРУЗЬЯ', '/api/friends/accept', true),
      btn('ОТКЛОНИТЬ', '/api/friends/decline'));
  }
  return btn('ДОБАВИТЬ В ДРУЗЬЯ', '/api/friends/request', true);
}

function editProfileModal(data) {
  const info = data.profileInfo || {};
  const birthdayInput = h('input', { type: 'date', value: info.birthday || '', style: { width: '100%' } });
  const cityInput = h('input', { maxlength: '60', value: info.city || '', placeholder: 'Город', style: { width: '100%' } });
  const aboutInput = h('textarea', { rows: '3', maxlength: '500', style: { width: '100%' } });
  aboutInput.value = info.about || '';
  const currentPasswordInput = h('input', { type: 'password', maxlength: '200', placeholder: 'Текущий пароль', style: { width: '100%' } });
  const newPasswordInput = h('input', { type: 'password', maxlength: '200', placeholder: 'Новый пароль (мин. 6 символов)', style: { width: '100%' } });
  openModal('РЕДАКТИРОВАТЬ СТРАНИЦУ', h('div', {},
    h('p', {}, T('День рождения:', 2, '', 'Tahoma', true), birthdayInput),
    h('p', {}, T('Город:', 2, '', 'Tahoma', true), cityInput),
    h('p', {}, T('О себе:', 2, '', 'Tahoma', true), aboutInput),
    h('p', {}, T('Текущий пароль:', 2, '', 'Tahoma', true), currentPasswordInput),
    h('p', {}, T('Новый пароль:', 2, '', 'Tahoma', true), newPasswordInput),
    h('div', { class: 'modal__actions' },
      h('button', { class: 'retro-btn retro-btn--small', type: 'button', onClick: closeModal }, T('ОТМЕНА', 1)),
      h('button', {
        class: 'retro-btn retro-btn--red', type: 'button',
        onClick: async () => {
          try {
            await api('/api/profile', {
              method: 'POST',
              body: { birthday: birthdayInput.value, city: cityInput.value.trim(), about: aboutInput.value.trim() },
            });
            closeModal();
            loadProfile(data.user.username);
            toast('Страница обновлена');
          } catch (error) { toast(error.message); }
        },
      }, T('СОХРАНИТЬ', 1, '#FAF5E1', 'Tahoma', true)),
      h('button', {
        class: 'retro-btn retro-btn--small', type: 'button',
        onClick: async () => {
          try {
            await api('/api/me/password', {
              method: 'POST',
              body: { oldPassword: currentPasswordInput.value, newPassword: newPasswordInput.value },
            });
            closeModal();
            loadProfile(data.user.username);
            toast('Пароль изменён');
          } catch (error) { toast(error.message); }
        },
      }, T('СМЕНИТЬ ПАРОЛЬ', 1, '#FAF5E1', 'Tahoma', true)),
    ),
  ));
}

async function loadProfileFriends(data) {
  const friendsBox = q('profileFriends');
  const requestsBox = q('profileRequests');
  if (!friendsBox) return;
  try {
    const result = await api(`/api/friends?user=${encodeURIComponent(data.user.username)}`);
    q('profileFriendsCount').replaceChildren(T(` · ${result.friends.length}`, 1, '#FAF5E1'));
    friendsBox.replaceChildren();
    for (const person of result.friends) {
      friendsBox.append(h('div', { class: 'online-row' },
        h('span', { class: `status-dot status-dot--${person.status}` }),
        profileLink(person.username, avatar(person, true)), ' ',
        profileLink(person.username, T(person.displayName, 2, '#7A0C12')),
        person.statusText
          ? h('div', { class: 'online-row__status' }, `${STATUS_LABEL[person.status]} · ${person.statusText}`)
          : null,
      ));
    }
    if (!result.friends.length) friendsBox.append(T('Друзей пока нет.', 1, '#777777'));
    requestsBox.replaceChildren();
    if (result.isMe && result.incoming.length) {
      requestsBox.append(h('div', {}, T('Заявки в друзья:', 2, '#7A0C12', 'Tahoma', true)));
      for (const person of result.incoming) {
        requestsBox.append(h('div', { class: 'online-row' },
          profileLink(person.username, T(person.displayName, 2, '#7A0C12')), ' ',
          h('button', {
            class: 'retro-btn retro-btn--small', type: 'button',
            onClick: async () => {
              try {
                await api('/api/friends/accept', { method: 'POST', body: { username: person.username } });
                loadProfile(data.user.username);
              } catch (error) { toast(error.message); }
            },
          }, T('ПРИНЯТЬ', 1)), ' ',
          h('button', {
            class: 'retro-btn retro-btn--small', type: 'button',
            onClick: async () => {
              try {
                await api('/api/friends/decline', { method: 'POST', body: { username: person.username } });
                loadProfile(data.user.username);
              } catch (error) { toast(error.message); }
            },
          }, T('ОТКЛОНИТЬ', 1)),
        ));
      }
    }
    const bdBox = q('profileBirthdays');
    if (bdBox) {
      bdBox.replaceChildren();
      if (result.isMe && result.birthdaysSoon?.length) {
        bdBox.append(h('div', {}, T('Скоро дни рождения:', 2, '#7A0C12', 'Tahoma', true)));
        for (const bday of result.birthdaysSoon) {
          const when = bday.inDays === 0 ? 'сегодня!' : bday.inDays === 1 ? 'завтра' : `через ${bday.inDays} дн.`;
          bdBox.append(h('div', { class: 'online-row' },
            profileLink(bday.username, T(bday.displayName, 2, '#7A0C12')), ' ',
            T(`— ${when}`, 1, '#555555')));
        }
      }
    }
  } catch { /* friends block is decorative on errors */ }
}

function renderProfileHeader(data) {
  const user = data.user;
  const head = q('profileHead');
  if (head) head.textContent = data.isMe ? 'МОЯ СТРАНИЦА' : `СТРАНИЦА @${user.username.toUpperCase()}`;
  q('profileAvatar').replaceChildren(avatarLarge(user));
  q('profileName').replaceChildren(T(user.displayName, 6, '#7A0C12', 'Impact, Arial Black'));
  q('profileHandle').replaceChildren(T(`@${user.username}`, 2, '#555555', 'Courier New'));
  q('profileDot').className = `status-dot status-dot--${user.status}`;
  q('profileStatus').textContent = user.statusText
    ? `${STATUS_LABEL[user.status]} · ${user.statusText}`
    : STATUS_LABEL[user.status];
  const joined = data.joinedAt ? new Date(data.joinedAt * 1000).toLocaleDateString('ru-RU') : '?';
  q('profileMeta').replaceChildren(
    T(`роль: ${user.roleLabel} · зарегистрирован: ${joined}${data.isMe ? ' · это вы' : ''}`, 2),
  );
  const info = data.profileInfo || {};
  const infoParts = [];
  if (info.city) infoParts.push(`город: ${info.city}`);
  if (info.birthday) {
    const born = new Date(`${info.birthday}T00:00:00`);
    if (!Number.isNaN(born.getTime())) {
      const nowDate = new Date();
      let years = nowDate.getFullYear() - born.getFullYear();
      if (nowDate < new Date(nowDate.getFullYear(), born.getMonth(), born.getDate())) years -= 1;
      const word = years % 10 === 1 && years % 100 !== 11 ? 'год'
        : years % 10 >= 2 && years % 10 <= 4 && (years % 100 < 10 || years % 100 >= 20) ? 'года' : 'лет';
      infoParts.push(`день рождения: ${born.toLocaleDateString('ru-RU')} (${years} ${word})`);
    }
  }
  q('profileInfo').replaceChildren(
    infoParts.length ? T(infoParts.join(' · '), 2) : '',
    info.about ? h('div', {}, T(info.about, 2, '#333333', 'Times New Roman')) : null,
  );
  const actions = q('profileActions');
  actions.replaceChildren();
  if (data.isMe) {
    actions.append(h('button', {
      class: 'retro-btn retro-btn--small', type: 'button', onClick: () => editProfileModal(data),
    }, T('РЕДАКТИРОВАТЬ СТРАНИЦУ', 1)));
  } else {
    actions.append(friendActionButton(data));
  }
  q('profileStats').replaceChildren(
    statCell('записей', data.stats.wallPosts),
    statCell('комментов', data.stats.wallComments),
    statCell('щитпостов', data.stats.feedPosts),
    statCell('пабликов', data.stats.publics),
    statCell('в гостевой', data.stats.guestbook),
  );
}

async function loadProfile(username = null) {
  const who = username || state.me?.username || '';
  startBubbles();
  loadGeoAuto();
  try {
    const data = await api(`/api/wall${who ? `?user=${encodeURIComponent(who)}` : ''}`);
    renderProfileHeader(data);
    document.title = `Говорилка 2003 :: ${data.user.displayName} :: страница`;
    const box = q('profilePosts');
    box.replaceChildren();
    const reload = () => loadProfile(data.user.username);
    for (const post of data.posts) box.append(renderPost(post, 'wall', reload));
    if (!data.posts.length) box.append(T('На стене пока пусто. Напиши первую запись.', 2, '#777777'));
    const input = q('profileWallInput');
    if (input) input.placeholder = data.isMe
      ? 'Что на уме?'
      : `Написать @${data.user.username} на стену...`;
    state.profileUsername = data.user.username;
    const photosBox = q('profilePhotos');
    photosBox.replaceChildren();
    for (const name of data.photos || []) {
      photosBox.append(h('a', { href: `/media/${name}`, target: '_blank', rel: 'noopener' },
        h('img', { src: `/media/${name}`, alt: 'фото', loading: 'lazy' })));
    }
    if (!(data.photos || []).length) photosBox.append(T('Фотографий пока нет.', 2, '#777777'));
    const albumsLink = q('albumsLink');
    if (albumsLink) albumsLink.href = `#/albums/${encodeURIComponent(data.user.username)}`;
    loadProfileFriends(data);
  } catch (error) { toast(error.message); }
}

/* ------------------------------------------- шрифт, пузыри, гео-виджеты */
const FONT_IDS = ['classic', 'tgmono', 'jetmono', 'courier', 'pixel'];

/* Новогоднее оформление: гирлянда сверху и снег на фоне. */
function initGarland() {
  const box = q('nyGarland');
  if (!box) return;
  const colors = ['#ff4444', '#ffd23f', '#4ade80', '#60a5fa', '#ff8ad8'];
  let timer = null;
  const build = () => {
    const W = window.innerWidth;
    const H = 56;
    const segs = Math.max(2, Math.round(W / 230));
    const segW = W / segs;
    const sag = 34;
    let svg = `<svg width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">`;
    let colorIdx = 0;
    for (let s = 0; s < segs; s += 1) {
      const x0 = s * segW;
      const x1 = x0 + segW;
      const cx = x0 + segW / 2;
      const cy = 4 + sag * 2;
      svg += `<path d="M ${x0.toFixed(1)} 4 Q ${cx.toFixed(1)} ${cy} ${x1.toFixed(1)} 4" fill="none" stroke="#232323" stroke-width="2.5"/>`;
      const bulbs = Math.max(5, Math.round(segW / 28));
      for (let i = 1; i <= bulbs; i += 1) {
        const t = i / (bulbs + 1);
        const mt = 1 - t;
        const px = mt * mt * x0 + 2 * mt * t * cx + t * t * x1;
        const py = mt * mt * 4 + 2 * mt * t * cy + t * t * 4;
        const c = colors[colorIdx % colors.length];
        colorIdx += 1;
        const delay = (-Math.random() * 2).toFixed(2);
        const dur = (1.2 + Math.random() * 1.2).toFixed(2);
        svg += `<circle class="ny-bulb" cx="${px.toFixed(1)}" cy="${(py + 7).toFixed(1)}" r="6" fill="${c}" stroke="#111111" stroke-width="1" style="--c:${c};animation-delay:${delay}s;animation-duration:${dur}s"/>`;
      }
    }
    svg += '</svg>';
    box.innerHTML = svg;
  };
  build();
  window.addEventListener('resize', () => {
    clearTimeout(timer);
    timer = setTimeout(build, 160);
  });
}

function initSnow() {
  const canvas = q('nySnow');
  if (!canvas || !canvas.getContext) return;
  const ctx = canvas.getContext('2d');
  let flakes = [];
  const resize = () => {
    canvas.width = window.innerWidth;
    canvas.height = window.innerHeight;
    const count = Math.min(150, Math.floor(window.innerWidth / 9));
    flakes = Array.from({ length: count }, () => ({
      x: Math.random() * canvas.width,
      y: Math.random() * canvas.height,
      r: 1 + Math.random() * 2.4,
      speed: 0.4 + Math.random() * 1.1,
      sway: Math.random() * Math.PI * 2,
      swaySpeed: 0.008 + Math.random() * 0.02,
    }));
  };
  resize();
  window.addEventListener('resize', resize);
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  const tick = () => {
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = 'rgba(255,255,255,0.9)';
    for (const f of flakes) {
      f.sway += f.swaySpeed;
      f.y += f.speed;
      f.x += Math.sin(f.sway) * 0.6;
      if (f.y > canvas.height + 4) { f.y = -4; f.x = Math.random() * canvas.width; }
      if (f.x > canvas.width + 4) f.x = -4;
      if (f.x < -4) f.x = canvas.width + 4;
      ctx.beginPath();
      ctx.arc(f.x, f.y, f.r, 0, Math.PI * 2);
      ctx.fill();
    }
    requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}

/* Новогодний отсчёт до 2027 и салют (авто в полночь + кнопка). */
const NY_TARGET = new Date(2027, 0, 1, 0, 0, 0).getTime();
let nyShow = null;
let nyFired = false;

function startFireworks(durationMs = 8000) {
  const canvas = q('nyFireworks');
  if (!canvas || !canvas.getContext) return;
  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  if (nyShow && nyShow.running) {
    nyShow.until = Math.max(nyShow.until, Date.now() + durationMs);
    return;
  }
  const ctx = canvas.getContext('2d');
  const resize = () => {
    canvas.width = window.innerWidth;
    canvas.height = window.innerHeight;
  };
  resize();
  const colors = ['#ff4444', '#ffd23f', '#4ade80', '#60a5fa', '#ff8ad8', '#ffffff', '#ff9f43'];
  let rockets = [];
  let sparks = [];
  let lastLaunch = 0;
  const state = { running: true, until: Date.now() + durationMs };
  nyShow = state;
  const launch = () => {
    rockets.push({
      x: 40 + Math.random() * (canvas.width - 80),
      y: canvas.height,
      vy: -(10 + Math.random() * 4),
      targetY: canvas.height * (0.22 + Math.random() * 0.35),
      color: colors[Math.floor(Math.random() * colors.length)],
    });
  };
  const explode = (r) => {
    const n = 70 + Math.floor(Math.random() * 50);
    for (let i = 0; i < n; i += 1) {
      const a = Math.random() * Math.PI * 2;
      const sp = 1 + Math.random() * 4.2;
      sparks.push({
        x: r.x, y: r.y,
        vx: Math.cos(a) * sp, vy: Math.sin(a) * sp,
        life: 1, decay: 0.008 + Math.random() * 0.012,
        color: r.color, size: 1 + Math.random() * 2,
      });
    }
  };
  const tick = () => {
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    if (Date.now() < state.until && Date.now() - lastLaunch > 260 + Math.random() * 420) {
      lastLaunch = Date.now();
      launch();
    }
    rockets = rockets.filter((r) => {
      r.y += r.vy;
      r.vy *= 0.99;
      ctx.fillStyle = r.color;
      ctx.beginPath();
      ctx.arc(r.x, r.y, 2.5, 0, Math.PI * 2);
      ctx.fill();
      if (r.y <= r.targetY) { explode(r); return false; }
      return r.y > -10;
    });
    sparks = sparks.filter((s) => {
      s.x += s.vx;
      s.y += s.vy;
      s.vy += 0.045;
      s.vx *= 0.99;
      s.life -= s.decay;
      if (s.life <= 0) return false;
      ctx.globalAlpha = Math.max(0, s.life);
      ctx.fillStyle = s.color;
      ctx.beginPath();
      ctx.arc(s.x, s.y, s.size, 0, Math.PI * 2);
      ctx.fill();
      ctx.globalAlpha = 1;
      return true;
    });
    if (Date.now() < state.until || rockets.length || sparks.length) {
      requestAnimationFrame(tick);
    } else {
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      state.running = false;
      nyShow = null;
    }
  };
  window.addEventListener('resize', resize);
  launch();
  launch();
  requestAnimationFrame(tick);
}

function initNewYearCountdown() {
  const out = q('nyCountdownTime');
  if (!out) return;
  const pad = (n) => String(n).padStart(2, '0');
  const update = () => {
    const diff = NY_TARGET - Date.now();
    if (diff <= 0) {
      out.textContent = '2027!';
      if (!nyFired) {
        nyFired = true;
        startFireworks(30000);
      }
      return;
    }
    const totalSec = Math.floor(diff / 1000);
    const d = Math.floor(totalSec / 86400);
    const h = Math.floor(totalSec % 86400 / 3600);
    const m = Math.floor(totalSec % 3600 / 60);
    const s = totalSec % 60;
    out.textContent = `${d} дн. ${pad(h)}:${pad(m)}:${pad(s)}`;
  };
  update();
  setInterval(update, 500);
  // Открыли страницу уже в первые минуты 2027-го — салют сразу.
  const nowMs = Date.now();
  if (nowMs >= NY_TARGET && nowMs < NY_TARGET + 15 * 60 * 1000) {
    nyFired = true;
    startFireworks(60000);
  }
}

function applyFont(name) {
  const chosen = FONT_IDS.includes(name) ? name : 'classic';
  document.body.dataset.font = chosen;
  try { localStorage.setItem('govorilka.font', chosen); } catch { /* ignore */ }
  const sel = q('fontSelect');
  if (sel) sel.value = chosen;
}

function startBubbles() {
  const box = q('profileBubbles');
  if (!box || state.bubblesTimer) return;
  const spawn = () => {
    if (q('view-profile')?.hidden || box.childElementCount >= 16) return;
    const size = 10 + Math.random() * 26;
    const bubble = h('span', { class: 'bubble' });
    bubble.style.width = `${size}px`;
    bubble.style.height = `${size}px`;
    bubble.style.left = `${Math.random() * 92}%`;
    bubble.style.animationDuration = `${5 + Math.random() * 4}s`;
    box.append(bubble);
    setTimeout(() => bubble.remove(), 9500);
  };
  spawn();
  spawn();
  state.bubblesTimer = setInterval(spawn, 1100);
}

function stopBubbles() {
  if (state.bubblesTimer) {
    clearInterval(state.bubblesTimer);
    state.bubblesTimer = null;
  }
}

function fmtTemp(value) {
  if (value === null || value === undefined) return '—';
  const rounded = Math.round(value);
  return `${rounded > 0 ? '+' : ''}${rounded}°`;
}

async function loadGeoNews() {
  const box = q('geoNews');
  if (!box) return;
  try {
    const data = await api('/api/geo/news');
    box.replaceChildren();
    for (const item of data.items) {
      const when = item.date
        ? new Date(item.date * 1000).toLocaleString('ru-RU', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
        : '';
      box.append(h('div', { class: 'geo-news-item' },
        h('a', { href: item.link, target: '_blank', rel: 'noopener' }, T(item.title, 2, '#7A0C12')),
        when ? ` ${when}` : '',
      ));
    }
    box.append(h('div', { class: 'geo-news-item' }, MONO(`источник: ${data.source} · обновлено только что`)));
  } catch { box.replaceChildren(T('Новости временно недоступны.', 2, '#777777')); }
}

async function loadGeoWeather(coords) {
  const box = q('geoWeather');
  if (!box) return;
  box.replaceChildren(T('спрашиваем погоду…', 2, '#777777'));
  try {
    const data = await api(`/api/geo/weather?lat=${coords.lat}&lon=${coords.lon}`);
    const text = `${data.icon} ${fmtTemp(data.temp)} · ${data.text} · ощущается ${fmtTemp(data.feelsLike)} · ветер ${Math.round(data.wind || 0)} км/ч`;
    box.replaceChildren(h('span', { class: 'geo-temp' }, T(text, 3, '#7A0C12')));
    const side = q('weatherBox');
    if (side) side.textContent = text;
  } catch { box.replaceChildren(T('Погода временно недоступна.', 2, '#777777')); }
}

function loadGeoAuto() {
  // Новости из профиля убраны по просьбе владельца; погода осталась.
  let saved = null;
  try { saved = JSON.parse(localStorage.getItem('govorilka.geo') || 'null'); } catch { /* ignore */ }
  if (saved && saved.lat) loadGeoWeather(saved);
}

function requestGeo() {
  const box = q('geoWeather');
  if (!box) return;
  if (!navigator.geolocation) {
    box.replaceChildren(T('Геолокация этим браузером не поддерживается.', 2, '#777777'));
    return;
  }
  box.replaceChildren(T('запрашиваем геолокацию…', 2, '#777777'));
  navigator.geolocation.getCurrentPosition(async (pos) => {
    const coords = { lat: pos.coords.latitude, lon: pos.coords.longitude };
    try { localStorage.setItem('govorilka.geo', JSON.stringify(coords)); } catch { /* ignore */ }
    await loadGeoWeather(coords);
  }, () => {
    box.replaceChildren(T('Геолокация запрещена — разреши доступ в браузере и попробуй снова.', 2, '#777777'));
  }, { timeout: 8000 });
}

/* ------------------------------------------------------------------ albums */
async function loadAlbums(username) {
  const who = username || state.me?.username || '';
  try {
    const data = await api(`/api/albums?user=${encodeURIComponent(who)}`);
    const head = q('albumsHead');
    if (head) head.textContent = data.isMe ? 'МОИ АЛЬБОМЫ' : `АЛЬБОМЫ @${data.owner.username.toUpperCase()}`;
    q('albumsOwnBox').hidden = !data.isMe;
    const box = q('albumList');
    box.replaceChildren();
    for (const album of data.albums) {
      box.append(h('div', { class: 'album-card' },
        h('a', { href: `#/album/${album.id}` },
          album.cover
            ? h('img', { class: 'album-card__cover', src: `/media/${album.cover}`, alt: album.title, loading: 'lazy' })
            : h('div', { class: 'album-card__cover album-card__cover--empty' }, T('нет фото', 1, '#777777'))),
        h('div', { class: 'album-card__title' },
          h('a', { href: `#/album/${album.id}` }, T(album.title, 2, '#7A0C12', 'Tahoma', true))),
        h('div', { class: 'album-card__meta' }, MONO(`фотографий: ${album.photoCount}`)),
      ));
    }
    if (!data.albums.length) box.append(T('Альбомов пока нет.', 2, '#777777'));
  } catch (error) { toast(error.message); }
}

async function loadAlbum(id) {
  try {
    const data = await api(`/api/albums/${id}`);
    const album = data.album;
    state.albumUser = album.ownerUsername;
    q('albumTitleHead').textContent = album.title.toUpperCase();
    const back = q('albumBack');
    if (back) back.href = `#/albums/${encodeURIComponent(album.ownerUsername)}`;
    q('albumActions').hidden = !data.isMe;
    const box = q('albumPhotos');
    box.replaceChildren();
    for (const photo of data.photos) {
      const cell = h('div', { class: 'album-photo' },
        h('a', { href: `/media/${photo.name}`, target: '_blank', rel: 'noopener' },
          h('img', { src: `/media/${photo.name}`, alt: 'фото', loading: 'lazy' })));
      if (data.isMe) {
        cell.append(h('button', {
          class: 'retro-btn retro-btn--small', type: 'button',
          onClick: async () => {
            try {
              await api(`/api/photos/${photo.id}`, { method: 'DELETE' });
              loadAlbum(id);
            } catch (error) { toast(error.message); }
          },
        }, T('УДАЛИТЬ', 1)));
      }
      box.append(cell);
    }
    if (!data.photos.length) box.append(T('В альбоме пока пусто.', 2, '#777777'));
  } catch (error) { toast(error.message); }
}

/* ------------------------------------------------------------ notifications */
async function refreshNotifBadge() {
  const badge = q('notifBadge');
  if (!badge || !state.me) return;
  try {
    const data = await api('/api/notifications');
    badge.hidden = !data.unread;
    badge.textContent = data.unread ? ` ${data.unread} ` : '';
  } catch { /* badge is decorative */ }
}

async function loadNotifications() {
  const box = q('notifList');
  if (!box) return;
  try {
    const data = await api('/api/notifications');
    box.replaceChildren();
    for (const item of data.items) {
      box.append(h('div', { class: `notif-item ${item.read ? '' : 'is-unread'}`.trim() },
        item.actor ? profileLink(item.actor.username, avatar(item.actor, true)) : null,
        h('span', {},
          item.actor ? profileLink(item.actor.username, T(item.actor.displayName, 2, '#7A0C12', 'Tahoma', true)) : null,
          ' ', T(item.text, 2),
          item.link ? h('div', {}, h('a', { href: `#${item.link}` }, T('посмотреть', 1, '#7A0C12'))) : null,
          h('div', {}, MONO(`${fmtDay(item.createdAt)} ${fmtTime(item.createdAt)}`)),
        ),
      ));
    }
    if (!data.items.length) {
      box.append(T('Уведомлений ещё нет. Появится, когда кто-то напишет на стене, лайкнет или подружится.', 2, '#777777'));
    }
    if (data.unread) {
      api('/api/notifications/read', { method: 'POST', body: {} })
        .then(refreshNotifBadge)
        .catch(() => {});
    }
  } catch (error) { toast(error.message); }
}

/* ------------------------------------------------------------------ feed */
function setFeedMode(mode) {
  state.feedMode = mode;
  q('feedTabAll')?.classList.toggle('is-on', mode === 'all');
  q('feedTabFriends')?.classList.toggle('is-on', mode === 'friends');
  loadFeed();
}

async function loadFeed() {
  try {
    const data = await api(state.feedMode === 'friends' ? '/api/feed/friends' : '/api/feed');
    const box = q('feedPosts');
    box.replaceChildren();
    for (const post of data.posts) box.append(renderPost(post, 'feed'));
    if (!data.posts.length) box.append(T(
      state.feedMode === 'friends'
        ? 'Друзья пока ничего не постили. Подружись с кем-нибудь на его странице.'
        : 'Лента пустая. Самое время.',
      2, '#777777'));
  } catch (error) { toast(error.message); }
}

function editWallPostModal(post, refresh) {
  const input = h('textarea', { rows: '3', maxlength: '2000', style: { width: '100%' } });
  input.value = post.body || '';
  openModal('ИЗМЕНИТЬ ЗАПИСЬ', h('div', {},
    input,
    h('div', { class: 'modal__actions' },
      h('button', { class: 'retro-btn retro-btn--small', type: 'button', onClick: closeModal }, T('ОТМЕНА', 1)),
      h('button', {
        class: 'retro-btn retro-btn--red', type: 'button',
        onClick: async () => {
          try {
            await api(`/api/wall/${post.id}`, { method: 'PATCH', body: { body: input.value.trim() } });
            closeModal();
            refresh();
            toast('Запись изменена');
          } catch (error) { toast(error.message); }
        },
      }, T('СОХРАНИТЬ', 1, '#FAF5E1', 'Tahoma', true)),
    ),
  ));
}

function renderPost(post, kind, reload = null) {
  const refresh = reload || (kind === 'wall' ? loadWall : loadFeed);
  const card = h('div', { class: 'post' });
  card.append(h('table', { cellpadding: '3', cellspacing: '0', width: '100%' },
    h('tr', {},
      h('td', { class: 'post__head' },
        profileLink(post.author.username, avatar(post.author, true)), ' ',
        h('b', {}, profileLink(post.author.username, T(post.author.displayName, 2, '#7A0C12'))),
        ' ', MONO(fmtDay(post.createdAt)),
      ),
    ),
  ));
  const body = h('div', { class: 'post__body' });
  if (post.title) {
    body.style.float = 'none';
    body.append(h('div', { class: 'post__title' }, T(post.title, 4, '#7A0C12', 'Tahoma', true)));
  }
  if (post.repostFrom) {
    body.append(h('div', { class: 'post__repost' },
      T('↻ перепост записи ', 1, '#777777'),
      profileLink(post.repostFrom, T(`@${post.repostFrom}`, 1, '#7A0C12'))));
  }
  appendMessageBody(body, post.body);
  if (post.image) body.append(h('br'), h('img', { class: 'post__image', src: `/media/${post.image}`, alt: 'картинка' }));
  card.append(body, h('div', { style: { clear: 'both' } }));

  const foot = h('div', { class: 'post__foot' });
  if (kind === 'feed') {
    const star = h('button', {
      class: `star-btn ${post.starred ? 'is-on' : ''}`, type: 'button',
      onClick: async () => {
        try {
          const result = await api(`/api/feed/${post.id}/star`, { method: 'POST' });
          star.classList.toggle('is-on', result.starred);
          count.textContent = `★ ${result.count}`;
        } catch (error) { toast(error.message); }
      },
    }, T(post.starred ? '★' : '☆', 3, '#7A0C12', 'Tahoma'));
    const count = h('span', {}, T(`★ ${post.stars}`, 2, '#7A0C12'));
    foot.append(star, ' ', count, ' ');
  }
  if (kind === 'wall') {
    const likeBtn = h('button', {
      class: `star-btn ${post.liked ? 'is-on' : ''}`, type: 'button',
      onClick: async () => {
        try {
          const result = await api(`/api/wall/${post.id}/like`, { method: 'POST' });
          likeBtn.classList.toggle('is-on', result.liked);
          likeCount.replaceChildren(T(`♥ ${result.likes}`, 2, '#7A0C12'));
        } catch (error) { toast(error.message); }
      },
    }, T(post.liked ? '♥' : '♡', 3, '#7A0C12', 'Tahoma'));
    const likeCount = h('span', {}, T(`♥ ${post.likes || 0}`, 2, '#7A0C12'));
    foot.append(likeBtn, ' ', likeCount, ' ');
    foot.append(' ', h('button', {
      class: 'retro-btn retro-btn--small', type: 'button',
      onClick: async () => {
        try {
          await api(`/api/wall/${post.id}/repost`, { method: 'POST' });
          toast('Запись теперь на твоей стене');
          refresh();
        } catch (error) { toast(error.message); }
      },
    }, T('ПОДЕЛИТЬСЯ', 1)));
    if (post.author.username === state.me?.username) {
      foot.append(' ', h('button', {
        class: 'retro-btn retro-btn--small', type: 'button',
        onClick: () => editWallPostModal(post, refresh),
      }, T('ИЗМЕНИТЬ', 1)));
    }
    if (post.author.username === state.me?.username || post.ownerUsername === state.me?.username) {
      foot.append(' ', h('button', {
        class: 'retro-btn retro-btn--small', type: 'button',
        onClick: async () => {
          if (!window.confirm('Удалить запись?')) return;
          try {
            await api(`/api/wall/${post.id}`, { method: 'DELETE' });
            refresh();
          } catch (error) { toast(error.message); }
        },
      }, T('УДАЛИТЬ', 1)));
    }
  }
  foot.append(h('button', {
    class: 'retro-btn retro-btn--small', type: 'button',
    onClick: () => comments.hidden = !comments.hidden,
  }, T('КОММЕНТАРИИ', 1)));
  card.append(foot);

  const comments = h('div', { hidden: true });
  for (const comment of post.comments || []) {
    const nameNode = T(`${comment.name}: `, 1, comment.anon ? '#777777' : '#7A0C12');
    const row = h('div', { class: `comment ${comment.anon ? 'comment--anon' : ''}` },
      h('span', { class: 'comment__name' }, comment.username && !comment.anon
        ? profileLink(comment.username, nameNode) : nameNode),
      h('span', {}, comment.body),
      ' ', MONO(fmtTime(comment.createdAt)),
    );
    if (comment.username && !comment.anon && comment.username === state.me?.username) {
      row.append(' ', h('button', {
        class: 'msg-action', type: 'button',
        onClick: async () => {
          try {
            await api(`/api/${kind}/comments/${comment.id}`, { method: 'DELETE' });
            refresh();
          } catch (error) { toast(error.message); }
        },
      }, T('[удалить]', 1, '#7A0C12')));
    }
    comments.append(row);
  }
  const nameInput = h('input', { maxlength: '40', placeholder: 'имя (для анонима)', style: { width: '140px' } });
  const bodyInput = h('input', { maxlength: '1000', placeholder: 'комментарий...', style: { width: '55%' } });
  const anon = h('input', { type: 'checkbox' });
  comments.append(h('div', { class: 'comment-form' },
    nameInput, ' ', bodyInput, ' ', anon, T(' анонимно ', 1), ' ',
    h('button', {
      class: 'retro-btn retro-btn--small', type: 'button',
      onClick: async () => {
        const text = bodyInput.value.trim();
        if (!text) return;
        try {
          await api(`/api/${kind === 'wall' ? 'wall' : 'feed'}/${post.id}/comments`, {
            method: 'POST',
            body: { body: text, anon: anon.checked, name: nameInput.value.trim() || 'Аноним' },
          });
          bodyInput.value = '';
          refresh();
        } catch (error) { toast(error.message); }
      },
    }, T('ОТПРАВИТЬ', 1)),
  ));
  card.append(comments);
  return card;
}

/* ---------------------------------------------------------------- publics */
function publicAvatarNode(pub, small = false) {
  const node = h('div', { class: `avatar ${small ? 'avatar--sm' : 'avatar--lg'}`.trim() });
  if (pub.avatar) node.append(h('img', { src: `/media/${pub.avatar}`, alt: pub.title || 'паблик' }));
  else node.append(initials(pub.title));
  node.style.background = '#7A0C12';
  return node;
}

function renderPublicCards(term = '') {
  const box = q('publicList');
  if (!box) return;
  const needle = term.trim().toLowerCase();
  const list = (state.publicsCache || []).filter((pub) =>
    !needle
    || pub.title.toLowerCase().includes(needle)
    || (pub.description || '').toLowerCase().includes(needle));
  box.replaceChildren();
  for (const pub of list) {
      box.append(h('div', { class: 'public-card' },
        h('table', { cellpadding: '4', cellspacing: '0', width: '100%' },
          h('tr', {},
            h('td', { width: '1', valign: 'top' }, publicAvatarNode(pub, true)),
            h('td', { valign: 'top' },
              h('a', { href: `#/public/${pub.slug}` }, h('span', { class: 'public-card__title' }, T(pub.title, 4, '#7A0C12', 'Tahoma', true))),
              pub.joined ? h('span', { class: 'public-role-badge' }, T(` ${pub.myRoleLabel} `, 1, '#FAF5E1')) : null,
              h('div', {}, T(pub.description, 2)),
              h('div', { class: 'public-card__meta' },
                MONO(`/public/${pub.slug} · участников: ${pub.memberCount} · записей: ${pub.postCount} · просмотров: ${pub.viewCount}`)),
            ),
          )),
      ));
    }
    if (!list.length) box.append(T(needle ? 'Ничего не нашлось по поиску.' : 'Пабликов пока нет. Создай первый!', 2, '#777777'));
}

async function loadPublics() {
  try {
    const data = await api('/api/publics');
    state.publicsCache = data.publics || [];
    renderPublicCards(q('publicSearch')?.value || '');
  } catch (error) { toast(error.message); }
}

function editPublicModal(slug, pub) {
  const titleInput = h('input', { maxlength: '60', value: pub.title, style: { width: '100%' } });
  const descInput = h('textarea', { rows: '2', maxlength: '200', style: { width: '100%' } });
  descInput.value = pub.description || '';
  const avatarInput = h('input', { type: 'file', accept: 'image/*' });
  openModal('РЕДАКТИРОВАТЬ ПАБЛИК', h('div', {},
    h('p', {}, T('Название:', 2, '', 'Tahoma', true), titleInput),
    h('p', {}, T('Описание:', 2, '', 'Tahoma', true), descInput),
    h('p', {}, T('Аватар паблика:', 2, '', 'Tahoma', true), avatarInput),
    h('div', { class: 'modal__actions' },
      h('button', { class: 'retro-btn retro-btn--small', type: 'button', onClick: closeModal }, T('ОТМЕНА', 1)),
      h('button', {
        class: 'retro-btn retro-btn--red', type: 'button',
        onClick: async () => {
          try {
            const payload = { title: titleInput.value.trim(), description: descInput.value.trim() };
            const file = avatarInput.files?.[0];
            if (file) payload.avatar = await uploadImage(file);
            await api(`/api/publics/${slug}/edit`, { method: 'POST', body: payload });
            closeModal();
            loadPublic(slug);
            toast('Паблик обновлён');
          } catch (error) { toast(error.message); }
        },
      }, T('СОХРАНИТЬ', 1, '#FAF5E1', 'Tahoma', true)),
    ),
  ));
}

function publicStatCell(label, value) {
  return h('td', { class: 'profile-stat' },
    h('div', { class: 'profile-stat__value' }, T(String(value), 4, '#FAF5E1', 'Impact, Arial Black')),
    h('div', { class: 'profile-stat__label' }, T(label, 1, '#E5C158')),
  );
}

async function loadPublic(slug) {
  try {
    const data = await api(`/api/publics/${slug}`);
    const pub = data.public;
    const perms = pub.permissions || {};
    const tint = ['#7A0C12', '#111111', '#8B0000', '#4b2a7a'][Math.abs([...slug].reduce((a, c) => a + c.charCodeAt(0), 0)) % 4];
    const joinButton = pub.myRole === 'owner'
      ? h('span', { class: 'public-role-badge' }, T(' ВЫ ВЛАДЕЛЕЦ ', 1, '#FAF5E1'))
      : h('button', {
          class: 'retro-btn retro-btn--red', type: 'button',
          onClick: async () => {
            try {
              await api(`/api/publics/${slug}/${pub.myRole ? 'leave' : 'join'}`, { method: 'POST' });
              loadPublic(slug);
            } catch (error) { toast(error.message); }
          },
        }, T(pub.myRole ? 'ОТПИСАТЬСЯ' : 'ПОДПИСАТЬСЯ', 1, '#FAF5E1', 'Tahoma', true));
    q('publicHero').replaceChildren(
      h('tr', {},
        h('td', { width: '1', valign: 'top', rowspan: '2' }, publicAvatarNode(pub)),
        h('td', { valign: 'top', style: { background: tint } },
          h('div', { class: 'site-hero__title' }, pub.title),
          h('div', { class: 'site-hero__meta' },
            `svyaz://public/${slug} · владелец: ${pub.ownerName || 'SYSOP'} · открыт ${fmtDay(pub.createdAt)}`),
          h('div', {}, T(pub.description, 2, '#F6F2E4', 'Times New Roman')),
        ),
      ),
      h('tr', {},
        h('td', { valign: 'top', style: { background: tint } },
          h('div', { class: 'public-actions' },
            joinButton, ' ',
            pub.myRole ? h('span', { class: 'public-role-badge' }, T(` ${pub.myRoleLabel} `, 1, '#FAF5E1')) : null,
            ' ',
            perms.canEdit ? h('button', {
              class: 'retro-btn retro-btn--small', type: 'button', onClick: () => editPublicModal(slug, pub),
            }, T('РЕДАКТИРОВАТЬ', 1)) : null,
          ),
          h('table', { cellpadding: '0', cellspacing: '0', class: 'public-stats' }, h('tr', {},
            publicStatCell('участников', data.stats.members),
            publicStatCell('записей', data.stats.posts),
            publicStatCell('просмотров', data.stats.views),
          )),
        ),
      ),
    );
    document.title = `${pub.title} :: Говорилка 2003`;

    const membersBox = q('publicMembers');
    membersBox.replaceChildren();
    for (const member of data.members) {
      const row = h('div', { class: 'online-row' },
        profileLink(member.username, avatar(member, true)), ' ',
        profileLink(member.username, T(member.displayName, 1, '#7A0C12')),
        ' ', T(`[${member.publicRoleLabel}]`, 1, '#555555'),
      );
      if (perms.canManageRoles && member.publicRole !== 'owner' && member.id !== state.me.id) {
        const sel = h('select', { class: 'role-select' },
          ...['admin', 'moderator', 'member'].map((r) => h('option', { value: r, selected: member.publicRole === r }, r)));
        sel.addEventListener('change', async () => {
          try {
            await api(`/api/publics/${slug}/members/${member.id}/role`, { method: 'POST', body: { role: sel.value } });
            loadPublic(slug);
            toast('Роль обновлена');
          } catch (error) { toast(error.message); }
        });
        row.append(' ', sel, ' ', h('button', {
          class: 'retro-btn retro-btn--small', type: 'button',
          onClick: async () => {
            try {
              await api(`/api/publics/${slug}/members/${member.id}/remove`, { method: 'POST' });
              loadPublic(slug);
            } catch (error) { toast(error.message); }
          },
        }, T('ИСКЛЮЧИТЬ', 1)));
      }
      membersBox.append(row);
    }
    if (!data.members.length) membersBox.append(T('Пока никого. Подпишись первым!', 1, '#777777'));

    const composerBox = q('publicComposerBox');
    composerBox.hidden = !perms.canPost;
    const box = q('publicPosts');
    box.replaceChildren();
    for (const post of data.posts) box.append(renderPublicPost(slug, post, pub));
    if (!data.posts.length) box.append(T('Записей пока нет.', 2, '#777777'));
    api(`/api/publics/${slug}/views`, {
      method: 'POST', body: { postIds: data.posts.map((p) => p.id) },
    }).catch(() => {});
  } catch (error) { toast(error.message); }
}

function renderPublicPost(slug, post, pub) {
  const perms = pub.permissions || {};
  const card = h('div', { class: `post ${post.pinned ? 'post--pinned' : ''}`.trim() });
  card.append(h('div', { class: 'post__head' },
    post.pinned ? T('★ ЗАКРЕПЛЕНО ', 1, '#7A0C12') : null,
    profileLink(post.author.username, avatar(post.author, true)), ' ',
    h('b', {}, post.author.username
      ? profileLink(post.author.username, T(post.authorName, 2, '#7A0C12'))
      : T(post.authorName, 2, '#7A0C12')),
    ' ', MONO(fmtDay(post.createdAt)),
    ' ', MONO(`просмотров: ${post.views}`)));
  const body = h('div', { class: 'post__body' });
  if (post.title) body.append(h('div', { class: 'post__title' }, T(post.title, 4, '#7A0C12', 'Tahoma', true)));
  appendMessageBody(body, post.body);
  if (post.image) body.append(h('br'), h('img', { class: 'post__image', src: `/media/${post.image}`, alt: 'картинка' }));
  card.append(body);

  const likeCount = h('span', {}, T(` ${post.likes} `, 2, '#7A0C12'));
  const likeBtn = h('button', {
    class: `star-btn ${post.liked ? 'is-on' : ''}`, type: 'button',
    onClick: async () => {
      try {
        const result = await api(`/api/publics/${slug}/posts/${post.id}/like`, { method: 'POST' });
        likeBtn.classList.toggle('is-on', result.liked);
        likeBtn.textContent = result.liked ? '♥' : '♡';
        likeCount.replaceChildren(T(` ${result.likes} `, 2, '#7A0C12'));
      } catch (error) { toast(error.message); }
    },
  }, post.liked ? '♥' : '♡');
  const comments = h('div', { hidden: true });
  const foot = h('div', { class: 'post__foot' },
    likeBtn, likeCount, ' ',
    h('button', { class: 'retro-btn retro-btn--small', type: 'button', onClick: () => { comments.hidden = !comments.hidden; } }, T('КОММЕНТАРИИ', 1)));
  if (perms.canPin) {
    foot.append(' ', h('button', {
      class: 'retro-btn retro-btn--small', type: 'button',
      onClick: async () => {
        try {
          await api(`/api/publics/${slug}/posts/${post.id}/pin`, { method: 'POST' });
          loadPublic(slug);
        } catch (error) { toast(error.message); }
      },
    }, T(post.pinned ? 'ОТКРЕПИТЬ' : 'ЗАКРЕПИТЬ', 1)));
  }
  if (perms.canModerate || post.author.username === state.me?.username) {
    foot.append(' ', h('button', {
      class: 'retro-btn retro-btn--small', type: 'button',
      onClick: async () => {
        if (!window.confirm('Удалить запись?')) return;
        try {
          await api(`/api/publics/${slug}/posts/${post.id}`, { method: 'DELETE' });
          loadPublic(slug);
        } catch (error) { toast(error.message); }
      },
    }, T('УДАЛИТЬ', 1)));
  }
  card.append(foot);

  for (const c of post.comments || []) {
    const nameNode = T(`${c.name}: `, 1, c.anon ? '#777777' : '#7A0C12');
    comments.append(h('div', { class: `comment ${c.anon ? 'comment--anon' : ''}` },
      h('b', {}, c.author?.username && !c.anon ? profileLink(c.author.username, nameNode) : nameNode),
      c.body, ' ', MONO(fmtTime(c.createdAt))));
  }
  const nameInput = h('input', { maxlength: '40', placeholder: 'имя', style: { width: '120px' } });
  const textInput = h('input', { maxlength: '1000', placeholder: 'комментарий...', style: { width: '50%' } });
  const anon = h('input', { type: 'checkbox' });
  comments.append(h('div', { class: 'comment-form' },
    nameInput, ' ', textInput, ' ', anon, T(' анонимно ', 1), ' ',
    h('button', {
      class: 'retro-btn retro-btn--small', type: 'button',
      onClick: async () => {
        const text = textInput.value.trim();
        if (!text) return;
        try {
          await api(`/api/publics/${slug}/comments`, {
            method: 'POST', body: { postId: post.id, body: text, anon: anon.checked, name: nameInput.value.trim() || 'Аноним' },
          });
          textInput.value = '';
          loadPublic(slug);
        } catch (error) { toast(error.message); }
      },
    }, T('ОТПРАВИТЬ', 1))));
  card.append(comments);
  return card;
}

/* --------------------------------------------------------------- guestbook */
async function loadGuestbook() {
  try {
    const data = await api('/api/guestbook');
    const box = q('guestEntries');
    box.replaceChildren();
    for (const entry of data.entries) {
      const head = h('div', { class: 'guest-entry__head' },
        T(entry.name, 3, '#7A0C12', 'Tahoma', true), ' ', MONO(fmtDay(entry.createdAt)));
      if (entry.homepage) {
        head.append(' · ', h('a', { href: entry.homepage, target: '_blank', rel: 'noopener' }, T(entry.homepage, 1, '#7A0C12', 'Courier New')));
      }
      box.append(h('div', { class: 'guest-entry' }, head, h('div', { class: 'guest-entry__body' }, entry.body)));
    }
  } catch (error) { toast(error.message); }
}

/* --------------------------------------------------------------- cassette */
const EQ_FREQS = [70, 180, 320, 600, 1000, 3000, 6000, 12000, 14000, 16000];
const musicState = {
  tracks: [],
  current: -1,
  audio: null,
  playing: false,
  shuffle: false,
  repeat: false,
  started: false,
  likes: loadMusicLikesStore(),
  ctx: null,
  source: null,
  preamp: null,
  filters: [],
  analyser: null,
  freqData: null,
  eqOn: true,
  eqAuto: true,
  eqGains: new Array(10).fill(0),
  preampGain: 0,
  raf: 0,
  viewSort: 'default',
};

function loadMusicLikesStore() {
  try { return JSON.parse(localStorage.getItem('boltalka_music_likes') || '{}') || {}; }
  catch { return {}; }
}
function saveMusicLikesStore() {
  try { localStorage.setItem('boltalka_music_likes', JSON.stringify(musicState.likes)); } catch {}
}
function trackId(t) { return String(t.id || t.trackId || t.url || ''); }
function trackTitle(t) { return t.title || t.trackName || t.name || 'Без названия'; }
function trackArtist(t) { return t.artist || t.artistName || t.subtitle || 'Неизвестный артист'; }
function trackDurMs(t) { return Number(t.durationMs || t.trackTimeMillis || (t.duration ? t.duration * 1000 : 0)) || 0; }
function trackDur(t) {
  const ms = trackDurMs(t);
  if (!ms) return '--:--';
  const sec = Math.floor(ms / 1000);
  return Math.floor(sec/60) + ':' + String(sec%60).padStart(2,'0');
}
function trackUrl(t) {
  if (t.previewUrl) return t.previewUrl;
  if (t.url) return t.url;
  return t.id ? `/api/music/stream/${encodeURIComponent(String(t.id))}` : '';
}
function fmtClock(sec) {
  sec = Math.max(0, Math.floor(sec || 0));
  return Math.floor(sec/60) + ':' + String(sec%60).padStart(2,'0');
}

function musicSetStatus(text) { const el = q('musicStatus'); if (el) el.textContent = text; }

function musicSetTicker() {
  const t = musicState.tracks[musicState.current];
  const el = q('musicTitle');
  if (!el) return;
  if (!t) { el.textContent = '*** BOLTALKA AMP *** НАЖМИ SEARCH ***'; return; }
  const line = `${trackTitle(t)} - ${trackArtist(t)}   ***   `;
  el.textContent = line + line;
}

/* ---------------------------------------------------------- audio graph */
function ensureAudio() {
  if (musicState.audio) return musicState.audio;
  const audio = new Audio();
  audio.preload = 'metadata';
  audio.volume = (Number(q('musicVol').value) || 80) / 100;
  audio.addEventListener('timeupdate', () => {
    if (!audio.duration) return;
    const val = Math.floor((audio.currentTime / audio.duration) * 1000);
    q('musicSeek').value = String(val);
    q('musicTimeCur').textContent = fmtClock(audio.currentTime);
    q('musicMiniTime').textContent = fmtClock(audio.currentTime);
  });
  audio.addEventListener('loadedmetadata', () => {
    q('musicTimeDur').textContent = fmtClock(audio.duration || 0);
  });
  audio.addEventListener('ended', () => {
    if (musicState.repeat) { audio.currentTime = 0; audio.play().catch(()=>{}); return; }
    playMusicNext(true);
  });
  audio.addEventListener('play', () => {
    musicState.playing = true;
    q('musicPlayMark').textContent = '▶';
    musicSetVizActive(true);
  });
  audio.addEventListener('pause', () => {
    musicState.playing = false;
    q('musicPlayMark').textContent = '||';
    musicSetVizActive(false);
  });
  audio.addEventListener('error', () => musicSetStatus('Ошибка воспроизведения трека.'));
  musicState.audio = audio;
  return audio;
}

function musicSetVizActive(active) {
  const viz = q('musicViz');
  if (viz) viz.classList.toggle('is-on', !!active);
}

function ensureGraph() {
  const audio = ensureAudio();
  if (musicState.ctx) return musicState.ctx;
  const Ctx = window.AudioContext || window.webkitAudioContext;
  if (!Ctx) return null;
  const ctx = new Ctx();
  const source = ctx.createMediaElementSource(audio);
  const preamp = ctx.createGain();
  preamp.gain.value = 1;
  const filters = EQ_FREQS.map((freq) => {
    const f = ctx.createBiquadFilter();
    f.type = 'peaking';
    f.frequency.value = freq;
    f.Q.value = 1.1;
    f.gain.value = 0;
    return f;
  });
  const analyser = ctx.createAnalyser();
  analyser.fftSize = 256;
  analyser.smoothingTimeConstant = 0.75;
  source.connect(preamp);
  let node = preamp;
  for (const f of filters) { node.connect(f); node = f; }
  node.connect(analyser);
  analyser.connect(ctx.destination);
  musicState.ctx = ctx;
  musicState.source = source;
  musicState.preamp = preamp;
  musicState.filters = filters;
  musicState.analyser = analyser;
  musicState.freqData = new Uint8Array(analyser.frequencyBinCount);
  return ctx;
}

async function resumeCtx() {
  const ctx = ensureGraph();
  if (ctx && ctx.state === 'suspended') await ctx.resume();
}

/* ------------------------------------------------------------- playlist */
function renderMusicList(tracks) {
  musicState.tracks = tracks || [];
  const box = q('musicList');
  if (!box) return;
  if (!musicState.tracks.length) {
    box.innerHTML = '<div class="wa__pl-empty">плейлист пуст. ищи треки выше.</div>';
    updatePlaylistFoot();
    return;
  }
  box.innerHTML = '';
  musicState.tracks.forEach((t, i) => {
    const liked = !!musicState.likes[trackId(t)];
    const row = document.createElement('button');
    row.type = 'button';
    row.className = 'wa__pl-item' + (i === musicState.current ? ' is-active' : '');
    row.dataset.idx = String(i);
    row.innerHTML = '<span class="wa__pl-num">' + (i + 1) + '.</span>' +
      '<span class="wa__pl-title">' + esc(trackTitle(t)) + '</span>' +
      '<span class="wa__pl-artist">' + esc(trackArtist(t)) + '</span>' +
      '<span class="wa__pl-dur">' + esc(trackDur(t)) + '</span>' +
      '<span class="wa__pl-like">' + (liked ? '♥' : '') + '</span>';
    row.addEventListener('click', () => playMusicIndex(i));
    row.addEventListener('dblclick', () => playMusicIndex(i));
    box.appendChild(row);
  });
  updatePlaylistFoot();
}

function updatePlaylistFoot() {
  const totalMs = musicState.tracks.reduce((a, t) => a + trackDurMs(t), 0);
  const sec = Math.floor(totalMs / 1000);
  q('musicTotalTime').textContent = Math.floor(sec/60) + ':' + String(sec%60).padStart(2,'0');
  q('musicCount').textContent = `${musicState.tracks.length} треков`;
}

function syncMusicActive() {
  qsa('.wa__pl-item', q('musicList')).forEach((el) => {
    el.classList.toggle('is-active', Number(el.dataset.idx) === musicState.current);
  });
  updateLikeButton();
  musicSetTicker();
  if (musicState.tracks[musicState.current] && musicState.current >= 0) {
    const el = q('musicList').querySelector('.is-active');
    if (el) el.scrollIntoView({ block: 'nearest' });
  }
}

/* ------------------------------------------------------------ transport */
async function playMusicIndex(i) {
  const t = musicState.tracks[i];
  if (!t) return;
  const url = trackUrl(t);
  if (!url) { musicSetStatus('У трека нет ссылки.'); return; }
  musicState.current = i;
  syncMusicActive();
  const audio = ensureAudio();
  await resumeCtx();
  audio.src = url;
  audio.currentTime = 0;
  musicSetStatus(`Загрузка: ${trackTitle(t)}...`);
  q('musicKbps').textContent = '128';
  try {
    await audio.play();
    musicSetStatus('Играет: ' + trackTitle(t));
    musicStartLoop();
  } catch (e) {
    musicSetStatus('Нажмите Play ещё раз (браузер блокирует автозвук).');
  }
}

function playMusicNext(fromEnded = false) {
  const n = musicState.tracks.length;
  if (!n) return;
  let next;
  if (musicState.shuffle) {
    if (n === 1) next = 0;
    else { do { next = Math.floor(Math.random() * n); } while (next === musicState.current); }
  } else {
    next = musicState.current + 1;
    if (next >= n) {
      if (fromEnded && !musicState.repeat) { musicSetStatus('Плейлист закончился.'); return; }
      next = 0;
    }
  }
  playMusicIndex(next);
}

function playMusicPrev() {
  const n = musicState.tracks.length;
  if (!n) return;
  const audio = musicState.audio;
  if (audio && audio.currentTime > 3) { audio.currentTime = 0; return; }
  let prev = musicState.current - 1;
  if (prev < 0) prev = n - 1;
  playMusicIndex(prev);
}

async function togglePlay() {
  const audio = ensureAudio();
  if (!audio.src && musicState.tracks.length) {
    playMusicIndex(musicState.current >= 0 ? musicState.current : 0);
    return;
  }
  await resumeCtx();
  if (audio.paused) {
    audio.play().then(() => musicStartLoop()).catch(() => musicSetStatus('Нажмите Play ещё раз.'));
  } else {
    audio.pause();
  }
}

function stopMusic() {
  const audio = musicState.audio;
  if (audio) { audio.pause(); audio.currentTime = 0; }
  musicState.playing = false;
  q('musicPlayMark').textContent = '■';
  q('musicTimeCur').textContent = '00:00';
  q('musicSeek').value = '0';
  musicSetVizActive(false);
  musicSetStatus('Остановлено.');
}

/* ------------------------------------------------------------ likes/add */
function updateLikeButton() {
  const btn = q('musicLikeBtn');
  if (!btn) return;
  const t = musicState.tracks[musicState.current];
  const liked = t && !!musicState.likes[trackId(t)];
  btn.classList.toggle('wa__tog--on', !!liked);
  btn.innerHTML = liked ? '&#9829;' : '&#9825;';
}
function toggleLikeCurrent() {
  const t = musicState.tracks[musicState.current];
  if (!t) { toast('Сначала выберите трек'); return; }
  const id = trackId(t);
  if (!id) return;
  if (musicState.likes[id]) delete musicState.likes[id];
  else musicState.likes[id] = { id, title: trackTitle(t), artist: trackArtist(t), durationMs: trackDurMs(t), likedAt: Date.now() };
  saveMusicLikesStore();
  renderMusicList(musicState.tracks);
  syncMusicActive();
}
function showLikedTracks() {
  const liked = Object.values(musicState.likes).sort((a, b) => (b.likedAt || 0) - (a.likedAt || 0));
  if (!liked.length) { toast('Лайков пока нет'); return; }
  renderMusicList(liked);
  musicSetStatus('Показаны лайкнутые треки.');
}

/* -------------------------------------------------------------- search */
async function searchMusic(term) {
  const query = (term ?? q('musicSearch').value).trim();
  if (!query) return;
  q('musicList').innerHTML = '<div class="wa__pl-empty">ищу в интернете...</div>';
  musicSetStatus('Поиск в интернете...');
  try {
    const data = await api('/api/music/search?q=' + encodeURIComponent(query));
    if (!data.tracks.length) {
      q('musicList').innerHTML = '<div class="wa__pl-empty">ничего не найдено.</div>';
      musicSetStatus('Ничего не найдено.');
      return;
    }
    renderMusicList(data.tracks);
    musicSetStatus(`Найдено: ${data.tracks.length}`);
  } catch (error) {
    q('musicList').innerHTML = '<div class="wa__pl-empty">ошибка поиска. проверь интернет.</div>';
    musicSetStatus('Ошибка поиска: ' + error.message);
  }
}

const MUSIC_DEFAULT_QUERIES = ['daft punk', 'depeche mode', 'the prodigy', 'kino', 'michael jackson', 'nirvana', 'linkin park', 'гаражные 90-е'];
async function openMusicView() {
  if (musicState.started) return;
  musicState.started = true;
  const randomQuery = MUSIC_DEFAULT_QUERIES[Math.floor(Math.random() * MUSIC_DEFAULT_QUERIES.length)];
  await searchMusic(randomQuery);
}

/* ----------------------------------------------------------- visualizer */
function musicStartLoop() {
  if (musicState.raf) return;
  const step = () => {
    drawSpectrum();
    drawEqLevels();
    musicState.raf = requestAnimationFrame(step);
  };
  musicState.raf = requestAnimationFrame(step);
}

function drawSpectrum() {
  const canvas = q('musicViz');
  const analyser = musicState.analyser;
  if (!canvas) return;
  const ctx = canvas.getContext('2d');
  const w = canvas.width, hgt = canvas.height;
  ctx.fillStyle = '#0a0f0a';
  ctx.fillRect(0, 0, w, hgt);
  if (!analyser) return;
  analyser.getByteFrequencyData(musicState.freqData);
  const data = musicState.freqData;
  const bars = 25;
  const gap = 1;
  const barW = Math.floor((w - gap * (bars - 1)) / bars);
  const usable = Math.min(data.length, 96);
  for (let i = 0; i < bars; i++) {
    const from = Math.floor((i / bars) * usable);
    const to = Math.max(from + 1, Math.floor(((i + 1) / bars) * usable));
    let sum = 0;
    for (let k = from; k < to; k++) sum += data[k] || 0;
    const v = (sum / (to - from)) / 255;
    const barH = Math.max(1, Math.round(v * (hgt - 2)));
    const x = i * (barW + gap);
    const grad = ctx.createLinearGradient(0, hgt, 0, 0);
    grad.addColorStop(0, '#00b000');
    grad.addColorStop(0.6, '#00e000');
    grad.addColorStop(0.85, '#d0e000');
    grad.addColorStop(1, '#e02020');
    ctx.fillStyle = grad;
    ctx.fillRect(x, hgt - barH, barW, barH);
    ctx.fillStyle = 'rgba(180,255,160,.8)';
    ctx.fillRect(x, Math.max(0, hgt - barH - 2), barW, 1);
  }
}

function bandLevel(freqMin, freqMax) {
  const analyser = musicState.analyser;
  if (!analyser || !musicState.eqAuto) return 0;
  analyser.getByteFrequencyData(musicState.freqData);
  const nyquist = musicState.ctx.sampleRate / 2;
  const bins = musicState.freqData.length;
  const from = Math.max(0, Math.floor((freqMin / nyquist) * bins));
  const to = Math.min(bins, Math.max(from + 1, Math.ceil((freqMax / nyquist) * bins)));
  let sum = 0;
  for (let i = from; i < to; i++) sum += musicState.freqData[i] || 0;
  return Math.min(1, (sum / (to - from)) / 210);
}

function drawEqLevels() {
  const bands = qsa('.wa__eq-band', q('musicEqBands'));
  if (!bands.length) return;
  bands.forEach((band, idx) => {
    const level = band.querySelector('.wa__eq-level');
    if (!level) return;
    let v;
    if (idx === 0) v = bandLevel(30, 16000) * 0.6;
    else {
      const freq = EQ_FREQS[idx - 1];
      v = bandLevel(freq * 0.7, freq * 1.45);
    }
    level.style.height = Math.round(v * 100) + '%';
  });
}

/* ----------------------------------------------------------- equalizer */
function buildEqBands() {
  const box = q('musicEqBands');
  if (!box) return;
  box.replaceChildren();
  [0, ...EQ_FREQS].forEach((freq, idx) => {
    const band = document.createElement('div');
    band.className = 'wa__eq-band';
    band.dataset.idx = String(idx);
    band.innerHTML = '<div class="wa__eq-track">' +
      '<div class="wa__eq-level"></div>' +
      '<div class="wa__eq-mid"></div>' +
      '<div class="wa__eq-thumb"></div>' +
      '</div>';
    box.appendChild(band);
    const thumb = band.querySelector('.wa__eq-thumb');
    const setFromEvent = (ev) => {
      const rect = band.getBoundingClientRect();
      const rel = Math.min(1, Math.max(0, (ev.clientY - rect.top) / rect.height));
      const gain = Math.round(12 - rel * 24);
      applyEqGain(idx, gain);
    };
    band.addEventListener('pointerdown', (ev) => {
      ev.preventDefault();
      band.setPointerCapture(ev.pointerId);
      setFromEvent(ev);
      const move = (e2) => setFromEvent(e2);
      const up = () => {
        band.removeEventListener('pointermove', move);
        band.removeEventListener('pointerup', up);
        band.removeEventListener('pointercancel', up);
      };
      band.addEventListener('pointermove', move);
      band.addEventListener('pointerup', up);
      band.addEventListener('pointercancel', up);
    });
  });
  syncEqThumbs();
}

function applyEqGain(idx, gain) {
  gain = Math.max(-12, Math.min(12, gain));
  if (idx === 0) {
    musicState.preampGain = gain;
    if (musicState.preamp) musicState.preamp.gain.value = musicState.eqOn ? Math.pow(10, gain / 20) : 1;
  } else {
    musicState.eqGains[idx - 1] = gain;
    const filter = musicState.filters[idx - 1];
    if (filter) filter.gain.value = musicState.eqOn ? gain : 0;
  }
  syncEqThumbs();
}

function syncEqThumbs() {
  qsa('.wa__eq-band', q('musicEqBands')).forEach((band, idx) => {
    const gain = idx === 0 ? musicState.preampGain : musicState.eqGains[idx - 1];
    const rel = (12 - gain) / 24;
    const thumb = band.querySelector('.wa__eq-thumb');
    if (thumb) thumb.style.top = Math.round(rel * 100) + '%';
  });
}

const EQ_PRESETS = {
  'Flat': [0,0,0,0,0,0,0,0,0,0],
  'Rock': [5,3,-1,-2,1,3,5,6,6,5],
  'Pop': [-1,2,4,5,4,1,-1,-1,-1,-1],
  'Dance': [6,5,2,0,0,-2,-3,-3,-1,0],
  'Metal': [6,4,-2,-4,-2,2,4,5,5,4],
  'Bass': [8,6,4,2,0,-2,-4,-6,-6,-6],
};
let eqPresetIdx = 0;
function cycleEqPreset() {
  const names = Object.keys(EQ_PRESETS);
  eqPresetIdx = (eqPresetIdx + 1) % names.length;
  const name = names[eqPresetIdx];
  EQ_PRESETS[name].forEach((g, i) => {
    musicState.eqGains[i] = g;
    if (musicState.filters[i]) musicState.filters[i].gain.value = musicState.eqOn ? g : 0;
  });
  syncEqThumbs();
  musicSetStatus('Эквалайзер: ' + name);
}

/* -------------------------------------------------------------- controls */
function initMusic() {
  buildEqBands();

  q('musicPlay').addEventListener('click', (e) => { e.preventDefault(); togglePlay(); });
  q('musicPause').addEventListener('click', (e) => { e.preventDefault(); const a = musicState.audio; if (a && !a.paused) a.pause(); });
  q('musicStop').addEventListener('click', (e) => { e.preventDefault(); stopMusic(); });
  q('musicPrev').addEventListener('click', (e) => { e.preventDefault(); playMusicPrev(); });
  q('musicNext').addEventListener('click', (e) => { e.preventDefault(); playMusicNext(false); });
  q('musicEject').addEventListener('click', (e) => { e.preventDefault(); toggleWindow('musicPlWindow'); });

  q('musicMiniPrev').addEventListener('click', (e) => { e.preventDefault(); playMusicPrev(); });
  q('musicMiniPlay').addEventListener('click', (e) => { e.preventDefault(); togglePlay(); });
  q('musicMiniPause').addEventListener('click', (e) => { e.preventDefault(); const a = musicState.audio; if (a && !a.paused) a.pause(); });
  q('musicMiniStop').addEventListener('click', (e) => { e.preventDefault(); stopMusic(); });
  q('musicMiniNext').addEventListener('click', (e) => { e.preventDefault(); playMusicNext(false); });

  q('musicSeek').addEventListener('input', (e) => {
    const a = musicState.audio;
    if (!a || !a.duration) return;
    a.currentTime = (Number(e.target.value) / 1000) * a.duration;
  });
  q('musicVol').addEventListener('input', (e) => {
    const a = ensureAudio();
    a.volume = (Number(e.target.value) || 0) / 100;
  });
  q('musicBal').addEventListener('input', (e) => {
    // balance is cosmetic here: mono/stereo indicator only
    const v = Number(e.target.value);
    q('musicMode').textContent = v === 0 ? 'STEREO' : (v < 0 ? 'LEFT' : 'RIGHT');
  });

  q('musicSearchBtn').addEventListener('click', (e) => { e.preventDefault(); searchMusic(); });
  q('musicSearch').addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); searchMusic(); } });
  q('musicLikesBtn').addEventListener('click', (e) => { e.preventDefault(); showLikedTracks(); });
  q('musicLikeBtn').addEventListener('click', (e) => { e.preventDefault(); toggleLikeCurrent(); });

  q('musicShuffle').addEventListener('click', (e) => {
    e.preventDefault();
    musicState.shuffle = !musicState.shuffle;
    q('musicShuffle').classList.toggle('wa__tog--on', musicState.shuffle);
    musicSetStatus(musicState.shuffle ? 'Shuffle вкл.' : 'Shuffle выкл.');
  });
  q('musicRepeat').addEventListener('click', (e) => {
    e.preventDefault();
    musicState.repeat = !musicState.repeat;
    q('musicRepeat').classList.toggle('wa__tog--on', musicState.repeat);
    musicSetStatus(musicState.repeat ? 'Repeat вкл.' : 'Repeat выкл.');
  });
  q('musicEqToggle').addEventListener('click', (e) => { e.preventDefault(); toggleWindow('musicEqWindow', 'musicEqToggle'); });
  q('musicPlToggle').addEventListener('click', (e) => { e.preventDefault(); toggleWindow('musicPlWindow', 'musicPlToggle'); });

  q('musicEqOn').addEventListener('click', (e) => {
    e.preventDefault();
    musicState.eqOn = !musicState.eqOn;
    q('musicEqOn').classList.toggle('wa__tog--on', musicState.eqOn);
    musicState.filters.forEach((f, i) => { f.gain.value = musicState.eqOn ? musicState.eqGains[i] : 0; });
    if (musicState.preamp) musicState.preamp.gain.value = musicState.eqOn ? Math.pow(10, musicState.preampGain / 20) : 1;
    musicSetStatus(musicState.eqOn ? 'EQ включён.' : 'EQ выключен.');
  });
  q('musicEqAuto').addEventListener('click', (e) => {
    e.preventDefault();
    musicState.eqAuto = !musicState.eqAuto;
    q('musicEqAuto').classList.toggle('wa__tog--on', musicState.eqAuto);
    if (!musicState.eqAuto) qsa('.wa__eq-level').forEach((el) => { el.style.height = '0%'; });
  });
  q('musicEqPresets').addEventListener('click', (e) => { e.preventDefault(); cycleEqPreset(); });

  q('musicAddBtn').addEventListener('click', async (e) => {
    e.preventDefault();
    const term = window.prompt('Что искать и добавить в плейлист?');
    if (term && term.trim()) await searchMusic(term.trim());
  });
  q('musicRemBtn').addEventListener('click', (e) => {
    e.preventDefault();
    if (musicState.current < 0) { toast('Выберите трек'); return; }
    musicState.tracks.splice(musicState.current, 1);
    if (musicState.current >= musicState.tracks.length) musicState.current = musicState.tracks.length - 1;
    renderMusicList(musicState.tracks);
    syncMusicActive();
  });
  q('musicSelBtn').addEventListener('click', (e) => {
    e.preventDefault();
    if (musicState.current >= 0) playMusicIndex(musicState.current);
  });
  q('musicMiscBtn').addEventListener('click', (e) => {
    e.preventDefault();
    const t = musicState.tracks[musicState.current];
    toast(t ? `${trackTitle(t)} — ${trackArtist(t)} (${trackDur(t)})` : 'Ничего не выбрано');
  });
  q('musicListOpts').addEventListener('click', (e) => {
    e.preventDefault();
    const order = ['default', 'title', 'artist', 'duration'];
    const next = order[(order.indexOf(musicState.viewSort) + 1) % order.length];
    musicState.viewSort = next;
    const sorted = [...musicState.tracks];
    if (next === 'title') sorted.sort((a, b) => trackTitle(a).localeCompare(trackTitle(b), 'ru'));
    if (next === 'artist') sorted.sort((a, b) => trackArtist(a).localeCompare(trackArtist(b), 'ru'));
    if (next === 'duration') sorted.sort((a, b) => trackDurMs(b) - trackDurMs(a));
    const currentTrack = musicState.tracks[musicState.current];
    renderMusicList(sorted);
    musicState.current = currentTrack ? sorted.indexOf(currentTrack) : -1;
    syncMusicActive();
    musicSetStatus('Сортировка: ' + next);
  });

  const audio = ensureAudio();
  audio.addEventListener('volumechange', () => {
    q('musicVol').value = String(Math.round(audio.volume * 100));
  });

  // classic title-bar buttons: minimize/close hide the EQ and playlist windows
  for (const [winId, togId] of [['musicEqWindow', 'musicEqToggle'], ['musicPlWindow', 'musicPlToggle']]) {
    qsa('.wa__tbtn', q(winId)).forEach((btn) => {
      btn.addEventListener('click', () => {
        q(winId).hidden = true;
        q(togId).classList.remove('wa__tog--on');
      });
    });
  }
}

function toggleWindow(id, toggleId) {
  const el = q(id);
  if (!el) return;
  el.hidden = !el.hidden;
  if (toggleId) q(toggleId).classList.toggle('wa__tog--on', !el.hidden);
}

function init() {
  document.querySelectorAll('[data-auth-tab]').forEach((tab) => {
    tab.addEventListener('click', () => setAuthMode(tab.dataset.authTab));
  });
  q('authForm').addEventListener('submit', submitAuth);
  q('logoutLink').addEventListener('click', (event) => { event.preventDefault(); logout(); });
  q('authResetLink').addEventListener('click', (event) => {
    event.preventDefault();
    openPasswordReset();
  });

  q('editStatusBtn').addEventListener('click', (event) => {
    event.preventDefault();
    q('statusEditor').hidden = !q('statusEditor').hidden;
  });
  q('meStatusLabel').style.cursor = 'pointer';
  q('meStatusLabel').addEventListener('click', () => {
    q('statusEditor').hidden = !q('statusEditor').hidden;
  });
  q('saveStatusBtn').addEventListener('click', saveStatus);

  q('soundBtn').addEventListener('click', (event) => {
    event.preventDefault();
    state.soundOn = !state.soundOn;
    localStorage.setItem('svyaz.sound', state.soundOn ? 'on' : 'off');
    renderSoundButton();
    if (state.soundOn) playPing();
  });
  q('notifyBtn').addEventListener('click', (event) => { event.preventDefault(); toggleNotify(); });

  q('createRoomBtn').addEventListener('click', openCreateRoom);
  q('joinRoomBtn').addEventListener('click', openJoinRoom);
  q('dmBack').addEventListener('click', () => {
    q('dmView').hidden = true;
    q('peopleList').hidden = false;
    state.dmChatId = null;
    stopDmPoll();
  });

  q('composer').addEventListener('submit', (event) => { event.preventDefault(); sendLobbyMessage(); });
  q('messageInput').addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      sendLobbyMessage();
    }
  });
  q('messageInput').addEventListener('input', () => {
    q('sendBtn').disabled = !q('messageInput').value.trim();
    autoGrow(q('messageInput'));
  });
  q('attachBtn').addEventListener('click', () => q('fileInput').click());
  q('fileInput').addEventListener('change', () => {
    const file = q('fileInput').files?.[0];
    q('fileInput').value = '';
    if (file) uploadChatFile(file);
  });

  q('stickerBtn').addEventListener('click', () => {
    const box = q('stickerPanel');
    box.hidden = !box.hidden;
    if (!box.hidden) buildStickerPanel(box, (file) => sendSticker(state.lobbyId, file, false));
  });
  q('dmStickerBtn').addEventListener('click', () => {
    const box = q('dmStickerPanel');
    box.hidden = !box.hidden;
    if (!box.hidden) buildStickerPanel(box, (file) => sendSticker(state.dmChatId, file, true));
  });

  try { applyFont(localStorage.getItem('govorilka.font') || 'classic'); } catch { applyFont('classic'); }
  q('fontSelect')?.addEventListener('change', (event) => applyFont(event.target.value));
  q('geoBtn')?.addEventListener('click', requestGeo);
  q('feedTabAll')?.addEventListener('click', () => setFeedMode('all'));
  q('feedTabFriends')?.addEventListener('click', () => setFeedMode('friends'));
  q('notifReadAll')?.addEventListener('click', async () => {
    try {
      await api('/api/notifications/read', { method: 'POST', body: {} });
      refreshNotifBadge();
      loadNotifications();
    } catch (error) { toast(error.message); }
  });
  initGarland();
  initSnow();
  initNewYearCountdown();
  q('nyFireworksBtn')?.addEventListener('click', () => startFireworks(8000));
  q('publicSearch')?.addEventListener('input', (event) => renderPublicCards(event.target.value));
  q('albumCreateBtn')?.addEventListener('click', async () => {
    const title = q('albumTitleInput')?.value.trim();
    if (!title) return;
    try {
      await api('/api/albums', { method: 'POST', body: { title } });
      q('albumTitleInput').value = '';
      loadAlbums(state.albumUser);
    } catch (error) { toast(error.message); }
  });
  q('albumAddBtn')?.addEventListener('click', async () => {
    const file = q('albumPhotoFile')?.files?.[0];
    if (!file || !state.albumId) return;
    try {
      const image = await uploadImage(file);
      await api(`/api/albums/${state.albumId}/photos`, { method: 'POST', body: { image } });
      q('albumPhotoFile').value = '';
      loadAlbum(state.albumId);
    } catch (error) { toast(error.message); }
  });
  q('albumDeleteBtn')?.addEventListener('click', async () => {
    if (!state.albumId || !window.confirm('Удалить альбом целиком?')) return;
    try {
      await api(`/api/albums/${state.albumId}`, { method: 'DELETE' });
      location.hash = `#/albums/${encodeURIComponent(state.albumUser || '')}`;
    } catch (error) { toast(error.message); }
  });

  q('avatarBtn').addEventListener('click', (event) => { event.preventDefault(); q('avatarFile').click(); });
  q('avatarFile').addEventListener('change', async () => {
    const file = q('avatarFile').files?.[0];
    if (!file) return;
    if (file.size > 2 * 1024 * 1024) {
      toast('Аватар больше 2 МБ');
      q('avatarFile').value = '';
      return;
    }
    try {
      const data = await api('/api/avatar', {
        method: 'POST', raw: file, headers: { 'Content-Type': file.type || 'image/png' },
      });
      state.me = { ...state.me, ...data.user };
      renderMe();
      if (state.view === 'profile') loadProfile(state.profileUsername);
      toast('Аватар обновлён');
    } catch (error) { toast(error.message); }
    q('avatarFile').value = '';
  });

  const panel = q('smileyPanel');
  [':)', ':(', ':D', ';)', ':P', '★'].forEach((code) => {
    panel.append(h('button', { type: 'button', title: code, onClick: () => {
      const input = q('messageInput');
      input.value += (input.value ? ' ' : '') + code;
      input.focus();
      q('sendBtn').disabled = false;
    } }, T(code, 2, '#7A0C12', 'Tahoma')));
  });
  const wall = q('smileyWall');
  [':)', ':(', ':D', ';)', ':P'].forEach((code) => {
    if (code === ':)') wall.append(h('img', { src: '/gif/smile.gif', width: '20', height: '20', alt: code }));
  });
  wall.append(h('img', { src: '/gif/new.gif', width: '44', height: '15', alt: 'new' }));
  wall.append(h('img', { src: '/gif/star.gif', width: '24', height: '24', alt: 'star' }));

  q('wallForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    const body = q('wallInput').value.trim();
    const file = q('wallFile').files?.[0];
    if (!body && !file) return;
    const image = file ? await uploadImage(file) : null;
    try {
      await api('/api/wall', { method: 'POST', body: { body, image } });
      q('wallInput').value = '';
      q('wallFile').value = '';
      loadWall();
    } catch (error) { toast(error.message); }
  });

  q('profileWallForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    const body = q('profileWallInput').value.trim();
    const file = q('profileWallFile').files?.[0];
    if (!body && !file) return;
    const image = file ? await uploadImage(file) : null;
    try {
      await api('/api/wall', {
        method: 'POST',
        body: { body, image, user: state.profileUsername || '' },
      });
      q('profileWallInput').value = '';
      q('profileWallFile').value = '';
      loadProfile(state.profileUsername);
    } catch (error) { toast(error.message); }
  });

  q('feedForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    const body = q('feedInput').value.trim();
    const title = q('feedTitle').value.trim();
    const file = q('feedFile').files?.[0];
    if (!body && !file) return;
    const image = file ? await uploadImage(file) : null;
    try {
      await api('/api/feed', { method: 'POST', body: { title, body, image } });
      q('feedInput').value = '';
      q('feedTitle').value = '';
      q('feedFile').value = '';
      loadFeed();
    } catch (error) { toast(error.message); }
  });

  q('publicForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    const title = q('publicTitle').value.trim();
    if (!title) return;
    try {
      const data = await api('/api/publics', {
        method: 'POST', body: { title, description: q('publicDesc').value.trim() },
      });
      q('publicTitle').value = '';
      q('publicDesc').value = '';
      location.hash = `#/public/${data.public.slug}`;
    } catch (error) { toast(error.message); }
  });

  q('publicPostForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    if (!state.publicSlug) return;
    const body = q('publicPostInput').value.trim();
    const title = q('publicPostTitle').value.trim();
    const file = q('publicPostFile').files?.[0];
    if (!body && !file) return;
    const image = file ? await uploadImage(file) : null;
    try {
      await api(`/api/publics/${state.publicSlug}/posts`, {
        method: 'POST', body: { title, body, image },
      });
      q('publicPostInput').value = '';
      q('publicPostTitle').value = '';
      q('publicPostFile').value = '';
      loadPublic(state.publicSlug);
    } catch (error) { toast(error.message); }
  });


  // music (Boltalka AMP)
  initMusic();

  q('dmComposer').addEventListener('submit', (event) => { event.preventDefault(); sendDmMessage(); });
  q('dmInput').addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      sendDmMessage();
    }
  });
  q('dmInput').addEventListener('input', () => autoGrow(q('dmInput')));

  q('guestForm').addEventListener('submit', async (event) => {
    event.preventDefault();
    const body = q('guestInput').value.trim();
    if (!body) { toast('Напишите сообщение для гостевой книги'); return; }
    try {
      await api('/api/guestbook', {
        method: 'POST',
        body: {
          name: q('guestName').value.trim(),
          homepage: q('guestHomepage').value.trim(),
          body,
          anon: q('guestAnon')?.checked || false,
        },
      });
      q('guestInput').value = '';
      if (q('guestHomepage')) q('guestHomepage').value = '';
      loadGuestbook();
      toast('Запись добавлена в гостевую книгу');
    } catch (error) { toast(error.message); }
  });

  let peopleTimer = null;
  q('peopleSearch')?.addEventListener('input', () => {
    const term = q('peopleSearch').value;
    clearTimeout(peopleTimer);
    peopleTimer = setTimeout(() => loadPeople(term), 220);
  });

  window.addEventListener('hashchange', route);
}

/* ----------------------------------------------------- missing tail parts */
function esc(value) {
  return String(value ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function qsa(selector, root = document) {
  return [...root.querySelectorAll(selector)];
}

function autoGrow(el) {
  if (!el) return;
  el.style.height = 'auto';
  el.style.height = Math.min(el.scrollHeight || 40, 180) + 'px';
}

function canManageChat(chat) {
  if (!state.me || !chat) return false;
  if (state.me.canModerate) return true;
  return chat.ownerId === state.me.id || chat.myRole === 'owner';
}

async function refreshChats() {
  const data = await api('/api/chats');
  setChats(data.chats);
  return data;
}

function renderPeople() {
  return loadPeople(q('peopleSearch')?.value || '');
}

function renderSoundButton() {
  const btn = q('soundBtn');
  if (!btn) return;
  const label = btn.querySelector('b, font') || btn;
  label.textContent = state.soundOn ? 'звук: вкл' : 'звук: выкл';
}

async function saveStatus() {
  try {
    const data = await api('/api/status', {
      method: 'POST',
      body: { status: q('statusSelect').value, text: q('statusText').value.trim() },
    });
    if (data.user) state.me = data.user;
    renderMe();
    q('statusEditor').hidden = true;
    toast('Статус сохранён');
  } catch (error) { toast(error.message); }
}

async function toggleNotify() {
  try {
    if (!('Notification' in window)) { toast('Уведомления не поддерживаются в этом браузере'); return; }
    if (Notification.permission === 'default') {
      const perm = await Notification.requestPermission();
      toast(perm === 'granted' ? 'Уведомления разрешены' : 'Уведомления запрещены');
      return;
    }
    toast(`Уведомления: ${Notification.permission}`);
  } catch { toast('Не удалось изменить уведомления'); }
}

function stopAll() {
  stopChatPoll();
  stopDmPoll();
  for (const timer of state.timers || []) {
    clearInterval(timer);
    clearTimeout(timer);
  }
  state.timers = [];
}

function enterApp(user, chats) {
  state.me = user;
  authScreen.hidden = true;
  appScreen.hidden = false;
  renderMe();
  renderSoundButton();
  refreshNotifBadge();
  setChats(chats || []);
  route();
}

function startAtmosphere() {
  const logLines = [
    'гость из 2003 зашёл на сайт',
    'трек перемотан на кассете... нет, в плейлисте',
    'мигающий баннер обновлён',
    'кто-то постучался в общий чат',
    'новый смайл добавлен в панель',
    'счётчик посетителей тикает',
    'в гостевой книге новая запись',
    'погодный виджет в сети передаёт +19°',
  ];
  const logBox = q('livingLog');
  if (logBox) {
    const pushLine = () => {
      const line = logLines[Math.floor(Math.random() * logLines.length)];
      logBox.prepend(h('div', {}, T(`> ${line}`, 1, '#555555', 'Courier New')));
      while (logBox.children.length > 14) logBox.lastChild?.remove();
    };
    pushLine(); pushLine();
    state.timers.push(setInterval(pushLine, 9000));
  }
  const banner = q('randomBanner');
  if (banner) {
    const texts = [
      'ВЫ ВЫИГРАЛИ МИЛЛИОН!',
      'НОВЫЕ СМАЙЛЫ УЖЕ ЗДЕСЬ!',
      'ПРИВЕТ ИЗ 2003!',
      'ОБЩИЙ ЧАТ ОТКРЫТ!',
      'МУЗЫКА ИГРАЕТ!',
      'САЙТ ЖИВЁТ СВОЕЙ ЖИЗНЬЮ!',
    ];
    let idx = 0;
    state.timers.push(setInterval(() => {
      idx = (idx + 1) % texts.length;
      banner.textContent = texts[idx];
    }, 8000));
  }
}

init();
startAtmosphere();

(async () => {
  try {
    const data = await api('/api/me');
    enterApp(data.user, data.chats);
  } catch {
    showAuth();
  }
})();
