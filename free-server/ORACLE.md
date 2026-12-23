# Говорилка на бесплатной VM Oracle Cloud (Always Free)

Постоянная виртуальная машина 24/7 с диском: сервер, туннели и сторож
крутятся сами, стабильная ссылка та же:
`https://boltalka-tunnel.kegor9440.workers.dev`

## Шаг 1. Аккаунт Oracle Cloud Free Tier

1. Откройте https://www.oracle.com/cloud/free/ → **Sign up for Free Tier**.
2. Укажите реальный email и пароль, выберите **Home Region** — это навсегда,
   выбирайте с запасом по местам: например `eu-frankfurt-1` или
   `eu-amsterdam-1`.
3. Подтвердите email и данные карты: нужна **не предоплаченная** карта для
   проверки личности. За Always Free ресурсы деньги не списывают (возможен
   временный тестовый холд ~$1, который вернётся). Вместе с Always Free дают
   $300 trial-кредита на 30 дней — **не создавайте платные шейпы**, иначе
   после trial начнутся списания.
4. Дождитесь письма о готовности аккаунта (может занять от пары минут до
   нескольких часов).

## Шаг 2. Создать VM

В консоли Oracle (☰ → Compute → Instances → **Create instance**):

- **Name:** `govorilka`
- **Image:** Ubuntu 24.04 (или 22.04)
- **Shape:** VM.Standard.A1.Flex (ARM), Always Free: **2 OCPU / 12 GB**.
  Если пишет «Out of host capacity» — попробуйте другую Availability Domain
  или позже; запасной вариант: VM.Standard.E2.1.Micro (AMD, 1 GB — Говорилке
  хватит).
- **Networking:** оставьте значения мастера VCN (публичная подсеть с
  интернет-шлюзом) — туннелям нужен исходящий интернет, входящие порты не нужны.
- **SSH keys:** выберите **Generate key pair**, скачайте приватный ключ
  (`.key`, показывается один раз) и сохраните его в телефон.

Нажмите **Create instance**, дождитесь состояния **Running**, запомните
публичный IP.

## Шаг 3. Токен Cloudflare для KV

Стабильная ссылка живёт в Cloudflare Worker, адрес туннеля лежит в KV.
Нужен токен с правом записи в KV этого аккаунта:

1. Войдите на https://dash.cloudflare.com (тот же аккаунт, что крутит
   `…kegor9440.workers.dev`; если забыли пароль — восстановите по email).
2. **My Profile → API Tokens → Create Token → Custom token**.
3. Permissions: **Account → Workers KV Storage → Edit**.
4. Создайте, скопируйте значение. Оно понадобится на следующем шаге
   (вводиться будет скрыто, в чат его писать не нужно).

## Шаг 4. Подключиться к VM и поставить Говорилку

Установите на телефон SSH-клиент **Termius** (бесплатный), создайте хост:
адрес — публичный IP из шага 2, пользователь `ubuntu`, порт `22`,
аутентификация по ключу (импортируйте скачанный `.key`).

В терминале VM выполните по одному:

```bash
sudo -i
apt-get update && apt-get install -y git
git clone https://github.com/kegor04/govorilka-2003.git /opt/govorilka
cd /opt/govorilka && bash free-server/oracle-setup.sh
```

Скрипт спросит Cloudflare-токен (скрытый ввод), поставит сторож как
автозапуск через systemd и поднимет сервер с двумя туннелями.

## Шаг 5. Проверка и переключение

Откройте с телефона:
`https://boltalka-tunnel.kegor9440.workers.dev/__tunnel/ping`

Если `ok: true` — VM стала основным домом Говорилки. Напишите мне
«ВМ готова» — я остановлю телефонный экземпляр, чтобы адрес публиковал
только сервер с VM, и всё проверю целиком.

Журнал на VM: `tail -f /tmp/opencode/govorilka-watchdog.log`,
статус службы: `systemctl status govorilka-watchdog`.
