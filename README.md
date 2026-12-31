<div align="center">

<img src=".github/social-preview.png" alt="Sayl: a download manager for Linux that needs no browser extension" width="100%">

**Click Download in your browser as usual, and the file goes to Sayl. No extension needed.**

[![Release](https://img.shields.io/github/v/release/mohammed-w-mosabeh/sayl?color=1f7ac4)](https://github.com/mohammed-w-mosabeh/sayl/releases/latest)
[![CI](https://github.com/mohammed-w-mosabeh/sayl/actions/workflows/ci.yml/badge.svg)](https://github.com/mohammed-w-mosabeh/sayl/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-GPL--3.0--or--later-blue)](LICENSE)
![Linux: X11 and Wayland](https://img.shields.io/badge/Linux-X11%20%7C%20Wayland-333)

[**Download**](https://github.com/mohammed-w-mosabeh/sayl/releases/latest) · [Screenshots](#screenshots) · [Features](#features) · [Install](#install) · [User guide](docs/USER_GUIDE.md) · [**العربية**](#سيل)

</div>

Sayl is an open-source download manager for Linux, with segmented downloads, a queue, schedules and
video downloads, in English and Arabic. Everything runs on your own computer: no account and no telemetry.

## Screenshots

<table>
<tr>
<td width="50%" align="center"><a href="docs/screenshots/main-en-light.png"><img src="docs/screenshots/main-en-light.png" alt="The download list"></a><br><sub><b>The download list</b></sub></td>
<td width="50%" align="center"><a href="docs/screenshots/main-ar-dark.png"><img src="docs/screenshots/main-ar-dark.png" alt="The download list in Arabic, dark"></a><br><sub><b>In Arabic, dark</b></sub></td>
</tr>
<tr>
<td width="50%" align="center"><a href="docs/screenshots/add-en-light.png"><img src="docs/screenshots/add-en-light.png" alt="Add a download"></a><br><sub><b>Add a download</b></sub></td>
<td width="50%" align="center"><a href="docs/screenshots/power-week-en-light.png"><img src="docs/screenshots/power-week-en-light.png" alt="Timetable and power"></a><br><sub><b>Timetable and power</b></sub></td>
</tr>
<tr>
<td width="50%" align="center"><a href="docs/screenshots/after-en-light.png"><img src="docs/screenshots/after-en-light.png" alt="After a download"></a><br><sub><b>After a download</b></sub></td>
<td width="50%" align="center"><a href="docs/screenshots/grab-en-light.png"><img src="docs/screenshots/grab-en-light.png" alt="Grab files from a site"></a><br><sub><b>Grab files from a site</b></sub></td>
</tr>
</table>

## Features

- **Fast downloads.** Up to 16 connections per file, resume after a crash or reboot, and
  automatic retry. A link that expires can be replaced and the download continues where it was.
- **Several connections at once.** One file over Wi-Fi, a cable and a phone, with a data quota
  for each metered one.
- **Send from your phone.** Share a link in any Android app and it downloads on the computer,
  directly over your own network.
- **Borrowed bandwidth.** A paired phone can lend its mobile data, and a friend on your network can
  help by scanning a code, with nothing to install.
- **Mirrors.** Large files with a published hash come from the fastest mirrors and the site at once.
- **Power cuts and data bundles.** Sayl pauses before a cut, goes on afterwards, and keeps to the hours
  of your night bundle.
- **No browser extension.** You click Download in Chrome or Firefox as usual and the file goes
  to Sayl. This works through a local proxy on your own machine. Copying a link and dropping a
  link on the floating target also work.
- **Video and audio.** Pick a quality, download playlists or only some of their items, extract
  audio, and embed subtitles (powered by yt-dlp, which Sayl keeps up to date).
- **Queue and scheduler.** Priorities, global and per-download speed limits, schedules that start
  or stop the queue or change the speed limit, and an action once the queue is done (shut down,
  suspend, or run a command).
- **Organised.** Categories, sorting rules with a preview and undo, unpacking, automatic checksum
  verification, history export and import, and statistics.
- **More ways in.** Batch downloads with number and letter ranges, a site grabber, torrents and
  magnet links, an outbound HTTP or SOCKS5 proxy, and logins for sites that need HTTP auth.
- **An API for your dashboard.** [`/v1`](docs/API.md) on this computer only, with tokens that may just read.
- **Desktop.** Tray icon, notifications, light and dark themes, full right-to-left Arabic.

## Install

Sayl needs a 64-bit Linux with glibc 2.35 or newer (Ubuntu 22.04, Debian 12, Fedora 36, or
newer). Download the `.deb` or the AppImage from the
[latest release](https://github.com/mohammed-w-mosabeh/sayl/releases/latest).

**Debian, Ubuntu, and derivatives**

```bash
sudo apt install ./Sayl_*_amd64.deb
```

apt installs `aria2` and `ffmpeg` with it. Or let a script download the latest release, check it against
`SHA256SUMS` and install it:

```bash
curl -fsSLO https://raw.githubusercontent.com/mohammed-w-mosabeh/sayl/main/scripts/install-sayl.sh
bash install-sayl.sh
```

**Android phone**

Install `Sayl-Helper_*.apk` from the same release (Android 10 or newer), then pair it in Settings → Phone.

**Any distribution (AppImage)**

```bash
chmod +x Sayl_*_amd64.AppImage
./Sayl_*_amd64.AppImage
```

The AppImage uses the `aria2c` and `ffmpeg` of your system. Check what is missing with
`./Sayl_*_amd64.AppImage sayl doctor`: it prints the install command for your distribution.

**From source**

```bash
git clone https://github.com/mohammed-w-mosabeh/sayl.git && cd sayl
uv sync
uv run sayl service install       # runs sayld now and at every login
cd desktop && pnpm install && pnpm tauri dev
```

## First steps

1. Open Sayl. The first time, it sets up `sayld`, the background service that does the
   downloading, to start with your desktop session. Closing the window never stops downloads.
2. An introduction shows three ways to send downloads to Sayl:
   - **Copy a link** in any program. This is on from the start.
   - **Click Download in your browser.** Off until you set it up, because Sayl then opens your
     browsers' encrypted connections on this computer, with a certificate made here. It explains this
     and asks first. Settings → Browser capture → **Remove capture completely** undoes all of it.
   - **Share from an Android phone,** with the Sayl Helper app.
3. Run `sayl doctor` and install anything it marks as missing.
4. Downloads you start from the app, the clipboard, the drop target, or the command line all
   land in the same list.

The [user guide](docs/USER_GUIDE.md) covers every feature and the `sayl` command line. If something does
not work, or terminal programs report certificate errors, see
[Troubleshooting](docs/TROUBLESHOOTING.md): it starts with `sayl doctor --fix`.

### Sway and other wlroots compositors

Nothing to configure. The first time you open Sayl it sets `sayld` to start with your login, and
`sayld` finds the running compositor itself. On sway it also asks for the drop target and the
video bar to float, without touching your configuration file. On an X11 window manager that does
not start `graphical-session.target`, such as i3, add these two lines to its configuration:

```text
exec systemctl --user import-environment DISPLAY XDG_SESSION_TYPE DBUS_SESSION_BUS_ADDRESS XAUTHORITY
exec systemctl --user start sayld.service
```

### Servers and machines without FUSE

`sayl` and `sayld` need no display, also from the AppImage. If the machine cannot mount
AppImages, run it unpacked:

```bash
./Sayl_*_amd64.AppImage --appimage-extract-and-run sayl add https://example.com/file.iso
```

`sayl service install` started that way remembers it.

## Known limits

- Version 1.1.0 is new. The phone app, lending mobile data, guest mode and the power schedule pass
  automated tests, but have not been tried on real devices yet.
  [Reports](https://github.com/mohammed-w-mosabeh/sayl/issues) are welcome.
- Downloads that a page builds with JavaScript (`blob:` or `data:` links, as MEGA does) never
  travel the network as a file, so they cannot be captured. The browser keeps handling them.
- DRM-protected services (Netflix, Shahid, Disney+, and others) are not supported, and never
  will be. Sayl reports them as protected content.
- GNOME on Wayland does not let applications watch the clipboard. Sayl checks the XWayland
  clipboard every 0.7 seconds instead, so a copied link can take up to 2 seconds to appear.

## Privacy and security

- Everything stays on your machine. `sayld`, its API, and the capture proxy listen on
  127.0.0.1 only, and the API needs a token that only your user can read.
- If you pair a phone, `sayld` also listens on your local network, for that phone's key only.
  Removing the phone closes it again.
- If you invite a guest, a small page is open on your local network until guest mode ends. Guests see
  the links they help with, never your cookies or logins.
- The capture certificate is created on your machine and never leaves it. Sayl never ships
  one. The private key is readable only by you.
- Cookies and login headers are stored encrypted with a key kept in your system keyring, and
  are never written to logs. Site passwords never leave the daemon.
- yt-dlp updates come from PyPI and are checked against PyPI's published SHA-256 hashes before
  they are used. You can turn automatic updates off in Settings.

## Uninstall

```bash
sayl capture uninstall    # restores your proxy settings and removes the certificate
sayl service uninstall    # stops sayld and removes it from your session
sudo apt remove sayl      # for the .deb, or delete the AppImage
```

Your downloads stay where they are. Settings and history are in `~/.config/sayl` and
`~/.local/share/sayl`; delete them to remove every trace.

## Contributing

Bug reports, ideas and pull requests are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md). Report a
vulnerability privately, as [SECURITY.md](SECURITY.md) describes. Changes are in the
[changelog](CHANGELOG.md).

## License

GPL-3.0-or-later. See [LICENSE](LICENSE), and [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) for
the work of others that Sayl uses.

---

<div dir="rtl" lang="ar">

# سيل

[English](#screenshots) · **العربية**

سيل مدير تنزيلات مفتوح المصدر لنظام لينكس، يعمل على X11 وWayland. يلتقط التنزيلات التي تبدؤها في
المتصفح دون أي إضافة للمتصفح، ويقدّم لك التنزيل المجزأ وقائمة الانتظار والجدولة وتنزيل الفيديو وكل
ما تتوقعه من مدير تنزيلات لسطح المكتب، بالعربية والإنجليزية.

## المزايا

- **تنزيل سريع.** حتى 16 اتصالًا للملف الواحد، واستئناف بعد انهيار النظام أو إعادة التشغيل، وإعادة
  محاولة تلقائية. وإذا انتهت صلاحية رابط يمكنك استبداله ليكمل التنزيل من حيث توقف.
- **عدة اتصالات معًا.** ملف واحد عبر الواي فاي والسلك والهاتف، مع حصة بيانات لكل اتصال محدود.
- **أرسل من هاتفك.** شارك رابطًا من أي تطبيق أندرويد فيُنزَّل على الحاسوب، مباشرة عبر شبكتك.
- **سرعة مستعارة.** يستطيع هاتف مقترن أن يعيرك بيانات الجوال، ويستطيع صديق على شبكتك أن يساعد بمسح
  رمز دون تثبيت أي شيء.
- **المرايا.** تأتي الملفات الكبيرة التي نُشرت بصمتها من أسرع المرايا ومن الموقع معًا.
- **انقطاع الكهرباء وباقات الإنترنت.** يتوقف سيل قبل الانقطاع ويتابع بعده، ويلتزم بساعات باقتك الليلية.
- **بلا إضافة للمتصفح.** تضغط زر التنزيل في كروم أو فايرفوكس كالمعتاد فيذهب الملف إلى سيل، عبر
  وسيط محلي يعمل على جهازك أنت. ويمكنك أيضًا نسخ الرابط أو إفلاته على الهدف العائم.
- **فيديو وصوت.** اختر الجودة، ونزّل قوائم التشغيل كاملة أو بعض عناصرها، واستخرج الصوت، وادمج
  الترجمات (بالاعتماد على yt-dlp الذي يحدّثه سيل تلقائيًا).
- **قائمة انتظار وجدولة.** أولويات، وحد للسرعة عام ولكل تنزيل، وجداول تبدأ القائمة أو توقفها أو
  تغيّر حد السرعة، وإجراء بعد انتهاء القائمة (إيقاف التشغيل أو السكون أو تشغيل أمر).
- **تنظيم.** فئات، وقواعد فرز لها معاينة وتراجع، وفك الضغط، وتحقق تلقائي من المجموع الاختباري، وتصدير
  السجل واستيراده، وإحصاءات.
- **طرق أخرى للإضافة.** تنزيل دفعات بنطاقات أرقام وحروف، وجامع ملفات المواقع، والتورنت وروابط
  المغناطيس، ووسيط صادر HTTP أو SOCKS5، وبيانات دخول للمواقع التي تطلب مصادقة HTTP.
- **واجهة برمجية للوحة معلوماتك.** [`/v1`](docs/API.md) على هذا الحاسوب فقط، برموز يمكن قصرها على القراءة.
- **سطح المكتب.** أيقونة في شريط النظام، وإشعارات، وسمة فاتحة وداكنة، وواجهة عربية كاملة من اليمين
  إلى اليسار.

## التثبيت

يحتاج سيل إلى لينكس 64 بت بمكتبة glibc ‏2.35 أو أحدث (أوبونتو 22.04 أو دبيان 12 أو فيدورا 36 أو
أحدث). نزّل حزمة `.deb` أو ملف AppImage من [أحدث إصدار](https://github.com/mohammed-w-mosabeh/sayl/releases/latest).

**دبيان وأوبونتو والتوزيعات المشتقة منهما**

<div dir="ltr">

```bash
sudo apt install ./Sayl_*_amd64.deb
```

</div>

يثبّت apt معها `aria2` و`ffmpeg`.

**أي توزيعة (AppImage)**

<div dir="ltr">

```bash
chmod +x Sayl_*_amd64.AppImage
./Sayl_*_amd64.AppImage
```

</div>

يستخدم ملف AppImage أداتي `aria2c` و`ffmpeg` المثبتتين في نظامك. لمعرفة الناقص شغّل
`./Sayl_*_amd64.AppImage sayl doctor`، فهو يطبع أمر التثبيت المناسب لتوزيعتك.

## الخطوات الأولى

1. افتح سيل. في المرة الأولى يجهّز `sayld`، وهي الخدمة الخلفية التي تتولى التنزيل، لتعمل مع جلسة
   سطح المكتب. إغلاق النافذة لا يوقف التنزيلات أبدًا.
2. تعرض مقدمةٌ ثلاث طرق لإرسال التنزيلات إلى سيل:
   - **انسخ رابطًا** في أي برنامج. هذه الطريقة مفعّلة من البداية.
   - **اضغط زر التنزيل في متصفحك.** متوقفة حتى تُعدّها، لأن سيل يفتح عندها اتصالات متصفحاتك المشفّرة
     على هذا الحاسوب بشهادة تُنشأ عليه. يشرح سيل ذلك ويسألك أولًا، ويمكنك إزالة كل ذلك من قسم الالتقاط
     من المتصفحات في الإعدادات.
   - **شارك من هاتف أندرويد** بتطبيق Sayl Helper.
3. شغّل `sayl doctor` وثبّت ما يظهر أنه ناقص.
4. كل ما تبدؤه من التطبيق أو الحافظة أو الهدف العائم أو سطر الأوامر يظهر في القائمة نفسها.

يشرح [دليل الاستخدام](docs/USER_GUIDE.md) (بالإنجليزية) كل الميزات وأوامر `sayl`. وإذا تعطّل شيء، أو
ظهرت في برامج الطرفية أخطاء شهادات، فراجع [حل المشكلات](docs/TROUBLESHOOTING.md) (بالإنجليزية)، وأول
خطوة فيه `sayl doctor --fix`.

### Sway ومراكب wlroots الأخرى

لا يلزمك أي إعداد. عند فتح سيل أول مرة تُضبط `sayld` لتبدأ مع تسجيل دخولك، وتعثر بنفسها على المركّب
العامل. وفي sway تطلب أيضًا أن يكون هدف الإفلات وشريط الفيديو نافذتين عائمتين دون المساس بملف
إعداداتك. أما مديرو نوافذ X11 الذين لا يبدؤون `graphical-session.target` مثل i3 فأضف إلى إعدادهم:

<div dir="ltr">

```text
exec systemctl --user import-environment DISPLAY XDG_SESSION_TYPE DBUS_SESSION_BUS_ADDRESS XAUTHORITY
exec systemctl --user start sayld.service
```

</div>

### الخوادم والأجهزة التي لا تدعم FUSE

لا يحتاج `sayl` ولا `sayld` إلى شاشة، حتى من ملف AppImage. وإن تعذّر على الجهاز تركيب ملفات AppImage
فشغّله مفكوكًا:

<div dir="ltr">

```bash
./Sayl_*_amd64.AppImage --appimage-extract-and-run sayl add https://example.com/file.iso
```

</div>

وإذا ثبّتّ الخدمة بهذه الطريقة عبر `sayl service install` فستتذكر ذلك.

## حدود معروفة

- الإصدار 1.1.0 جديد. اجتاز تطبيق الهاتف وإعارة بيانات الجوال ووضع الضيوف وجدول الكهرباء الاختبارات
  الآلية، لكنها لم تُجرَّب على أجهزة حقيقية بعد. نرحب [ببلاغاتكم](https://github.com/mohammed-w-mosabeh/sayl/issues).
- التنزيلات التي تبنيها الصفحة بجافاسكربت (روابط `blob:` أو `data:` كما يفعل موقع MEGA) لا تمر
  عبر الشبكة كملف، فلا يمكن التقاطها، ويستمر المتصفح في التعامل معها.
- الخدمات المحمية بإدارة الحقوق الرقمية DRM (نتفليكس وشاهد وديزني+ وغيرها) غير مدعومة ولن تكون،
  ويعرضها سيل على أنها محتوى محمي.
- لا يسمح جنوم على Wayland للتطبيقات بمراقبة الحافظة، لذا يفحص سيل حافظة XWayland كل 0.7 ثانية،
  وقد يستغرق ظهور الرابط المنسوخ ثانيتين.

## الخصوصية والأمان

- كل شيء يبقى على جهازك. تستمع `sayld` وواجهتها البرمجية ووسيط الالتقاط على العنوان 127.0.0.1
  فقط، وتتطلب الواجهة رمزًا لا يقرؤه غير مستخدمك.
- إذا أقرنت هاتفًا تستمع `sayld` أيضًا على شبكتك المحلية، ولمفتاح ذلك الهاتف وحده. وإزالة الهاتف
  تغلق ذلك.
- إذا دعوت ضيفًا تُفتح صفحة صغيرة على شبكتك المحلية حتى ينتهي وضع الضيوف. يرى الضيوف الروابط التي
  يساعدون فيها، ولا يرون ملفات الارتباط أو بيانات دخولك أبدًا.
- تُنشأ شهادة الالتقاط على جهازك ولا تغادره، ولا يأتي سيل بأي شهادة جاهزة. والمفتاح الخاص لا يقرؤه
  غيرك.
- تُخزَّن ملفات تعريف الارتباط وترويسات الدخول مشفرة بمفتاح محفوظ في حلقة مفاتيح النظام، ولا تُكتب
  في السجلات أبدًا. وكلمات مرور المواقع لا تغادر الخدمة.
- تأتي تحديثات yt-dlp من PyPI، ويُتحقق منها ببصمات SHA-256 المنشورة هناك قبل استخدامها. ويمكنك
  إيقاف التحديث التلقائي من الإعدادات.

## إزالة التثبيت

<div dir="ltr">

```bash
sayl capture uninstall
sayl service uninstall
sudo apt remove sayl
```

</div>

يعيد الأمر الأول إعدادات الوسيط ويزيل الشهادة، ويوقف الثاني `sayld` ويزيلها من جلستك، ويزيل الثالث
حزمة `.deb` (أو احذف ملف AppImage). تبقى ملفاتك المنزّلة في مكانها، أما الإعدادات والسجل ففي
`~/.config/sayl` و`~/.local/share/sayl`، احذفهما لإزالة كل أثر.

## الترخيص

GPL-3.0-or-later. راجع ملف [LICENSE](LICENSE)، وملف [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)
لأعمال الآخرين التي يستخدمها سيل.

</div>
