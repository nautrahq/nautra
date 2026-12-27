// SPDX-License-Identifier: Apache-2.0
// The words of the page in its three languages; the application inside is told which one is chosen.
export const LANGUAGES = { en: 'English', ja: '日本語', zh: '中文' };

const words = {
  starting: { en: 'Starting {name}', ja: '{name} を起動しています', zh: '正在启动 {name}' },
  loading: { en: 'Downloading Nautra and the image', ja: 'Nautra とイメージをダウンロードしています', zh: '正在下载 Nautra 和镜像' },
  booting: { en: '{name} is starting', ja: '{name} を起動しています', zh: '{name} 正在启动' },
  works: { en: 'How it works', ja: '仕組み', zh: '工作原理' },
  close: { en: 'Back to the app', ja: '画面に戻る', zh: '返回应用' },
  inside: { en: 'Everything below runs in a Web Worker', ja: 'ここから下は Web Worker の中', zh: '以下都在 Web Worker 中运行' },
  coming: { en: 'Starting', ja: '起動中', zh: '启动中' },
  screen: { en: 'Screen', ja: '画面', zh: '画面' },
  image: { en: 'Linux image, as it is published', ja: '公開されたままの Linux イメージ', zh: '原样使用的 Linux 镜像' },
  engine: { en: 'Translates arm64 code to Wasm', ja: 'arm64 の命令を Wasm に変換', zh: '把 arm64 指令转换为 Wasm' },
  screenIs: { en: 'Clicks and forms reach the server below', ja: 'クリックもフォームも下のサーバーに届く', zh: '点击和表单都会送达下方的服务器' },
  help: {
    en: 'There is no server behind this page. The image runs inside this tab, and what you change is gone when you reload.',
    ja: 'このページの先にサーバーはありません。イメージはこのタブの中で動き、変えた内容は再読み込みで消えます。',
    zh: '此页面背后没有服务器。镜像就在此标签页中运行，刷新后你所做的更改会消失。'
  },
  elapsed: { en: 'seconds', ja: '秒', zh: '秒' },
  badFirst: { en: 'The first page answered {status}', ja: '最初のページが {status} を返しました', zh: '首页返回了 {status}' },
  running: { en: '{name} is running', ja: '{name} が動いています', zh: '{name} 正在运行' },
  failed: { en: '{name} could not run', ja: '{name} を動かせませんでした', zh: '{name} 无法运行' },
  preparing: { en: 'Getting ready', ja: '準備しています', zh: '正在准备' },
  opening: { en: 'Opening the first page', ja: '画面を開いています', zh: '正在打开页面' },
  took: { en: 'Started in {seconds} seconds', ja: '{seconds}秒で起動しました', zh: '启动用时 {seconds} 秒' },
  download: { en: 'Download', ja: 'ダウンロード', zh: '下载' },
  progress: { en: 'Progress of the start', ja: '起動の進み具合', zh: '启动进度' },
  parts: { en: 'What this page runs on', ja: 'このページを動かしている部品', zh: '运行此页面的各个部分' },
  back: { en: 'Back', ja: '戻る', zh: '后退' },
  reload: { en: 'Reload', ja: '再読み込み', zh: '刷新' },
  path: { en: 'Path in the application', ja: 'アプリ内のパス', zh: '应用内的路径' },
  language: { en: 'Language', ja: '言語', zh: '语言' },
  retry: { en: 'Load again', ja: 'もう一度読み込む', zh: '重新加载' },
  waiting: { en: 'Waiting', ja: '待機中', zh: '等待中' },
  received: { en: '{size} MB received', ja: '{size} MB 受信済み', zh: '已接收 {size} MB' },
  translated: { en: '{count} pieces translated', ja: '{count} か所を変換', zh: '已转换 {count} 处' },
  up: { en: 'Running', ja: '動作中', zh: '运行中' },
  shown: { en: 'Showing', ja: '表示中', zh: '显示中' },
  stopped: { en: 'Stopped', ja: '停止', zh: '已停止' },
  noJspi: {
    en: 'This browser lacks a WebAssembly feature that Nautra needs (JSPI). Please open this page in a recent Chrome, Edge or Firefox on a computer.',
    ja: 'このブラウザには、Nautra の実行に必要な WebAssembly の機能（JSPI）がありません。パソコンの新しい Chrome、Edge、Firefox で開いてください。',
    zh: '此浏览器缺少 Nautra 所需的 WebAssembly 功能（JSPI）。请在电脑上用新版 Chrome、Edge 或 Firefox 打开。'
  },
  noWorker: {
    en: 'Service workers are not available here. If this is a private window, please use a normal one.',
    ja: 'このブラウザでは Service Worker を使えません。プライベートウィンドウなら、通常のウィンドウで開いてください。',
    zh: '此浏览器无法使用 Service Worker。如果是无痕窗口，请改用普通窗口。'
  },
  otherTab: {
    en: 'It is already running in another tab. Use that tab, or close it and open this page again.',
    ja: '別のタブで動いています。そのタブを使うか、閉じてからもう一度開いてください。',
    zh: '已在另一个标签页中运行。请使用那个标签页，或关闭后重新打开。'
  },
  notFetched: { en: 'Could not fetch {url} ({status})', ja: '{url} を取得できませんでした（{status}）', zh: '无法获取 {url}（{status}）' },
  linuxEnded: { en: 'The program ended with code {code}', ja: 'プログラムが終了しました（終了コード {code}）', zh: '程序已退出（退出码 {code}）' },
  cut: { en: 'The answer of the server was cut short', ja: 'サーバーからの応答が途中で切れました', zh: '服务器的响应中断' }
};

const KEY = 'nautra-language';
let chosen;
try {
  chosen = localStorage.getItem(KEY);
} catch {
  /* no storage: the language of the browser */
}
let language = chosen in LANGUAGES ? chosen : (navigator.languages.map(tag => tag.slice(0, 2)).find(tag => tag in LANGUAGES) ?? 'en');

export const current = () => language;
// What the application is asked for: the language chosen here, or else the browser's own.
export const asked = () => (chosen in LANGUAGES ? chosen : navigator.languages.join(','));
export function choose(next) {
  language = chosen = next;
  try {
    localStorage.setItem(KEY, next);
  } catch {
    /* kept for this visit only */
  }
}

// One of the words above by its name, or an object with all three; a plain string is the same in each.
export function say(what, values = {}) {
  const text = typeof what === 'string' ? (words[what]?.[language] ?? what) : what[language];
  return text.replace(/\{(\w+)\}/g, (_, name) => values[name] ?? '');
}

// Errors cross from the worker as a name and its values, and are put into words on the page.
export class Said extends Error {
  constructor(what, values) {
    super(say(what, values));
    this.said = { what, values };
  }
}
