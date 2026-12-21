# Говорилка на бесплатном мини-сервере

Говорилка написана только на стандартной библиотеке Python 3 (`http.server` +
SQLite), поэтому ей не нужны платные сервисы и зависимости. Этот набор
позволяет поднять её на любом бесплатном тарифе одной командой.

## Что важно знать

- Сервер слушает `0.0.0.0:$PORT` (переменная `PORT` поддерживается: Render,
  Fly.io и Railway подставляют её сами; локально по умолчанию 8770).
- Данные (аккаунты, стены, паблики, загрузки) лежат в `messenger/data/`.
  На Fly.io для них подключён volume; на Render бесплатный диск эфемерный —
  после передеплоя база начнётся с чистого листа.
- Первый зарегистрированный пользователь на новом сервере становится
  владельцем (owner) автоматически.
- Кассетный плеер в образ **не входит**: он остаётся только дома на
  `127.0.0.1:8765` (публичный доступ к плееру закрыт намеренно, PIN
  `soda-2026` — для локальной сети). Вкладка «Музыка» на публичном сервере
  покажет, что плеер недоступен, остальной сайт работает полностью.
- Текущий живой адрес с телефона: `https://boltalka-tunnel.kegor9440.workers.dev`
  (Pinggy-туннель + Cloudflare Worker). После деплоя на бесплатный сервер
  адрес станет постоянным, а `boltalka.is-a.dev` можно будет нацелить на него
  вместо Pages-прокси.

## Вариант 1 — Render (бесплатно, без карты)

1. Зарегистрируйтесь на render.com (вход через GitHub).
2. «New +» → «Blueprint», выберите этот репозиторий — Render прочитает
   `render.yaml` в корне и соберёт Docker-образ из `free-server/Dockerfile`.
3. После деплоя сайт будет на `https://govorilka-2003.onrender.com`
   (имя можно поменять).
4. Минус бесплатного тарифа: сервис «засыпает» после бездействия, первый
   запрос после паузы ждёт ~30–60 секунд.

## Вариант 2 — Fly.io (образ из этого репозитория)

```bash
# нужен flyctl: https://fly.io/docs/flyctl/install/
fly launch --config free-server/fly.toml --no-deploy
fly volumes create govorilka_data --region ams --size 1
fly deploy --config free-server/fly.toml
fly open
```

Новые аккаунты Fly.io могут попросить привязать карту (сам тариф машинок —
в пределах бесплатного allowance, пока хватает).

## Вариант 3 — Oracle Cloud Always Free / любой VPS

На всегда-бесплатной ARM-машинке Oracle (или любом VPS):

```bash
git clone <этот репозиторий> govorilka && cd govorilka
bash free-server/start.sh            # или:
MESSENGER_PORT=9000 bash free-server/start.sh
```

Перед публичным доступом поставьте HTTPS (Caddy/nginx reverse-proxy на
8770), иначе сессии ходят по открытому HTTP.

## Локальная проверка образа

```bash
docker build -f free-server/Dockerfile -t govorilka .
docker run --rm -p 8770:8770 -v govorilka-data:/app/messenger/data govorilka
# открыть http://127.0.0.1:8770
```
