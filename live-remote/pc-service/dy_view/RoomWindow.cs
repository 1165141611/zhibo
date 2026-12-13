// 独立 WebView2 看播窗口。只向启动它的进程传递本场消息，没有任何发送或自动回复操作。
using System;
using System.Collections.Generic;
using System.IO;
using System.Drawing;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using System.Web.Script.Serialization;
using System.Text.RegularExpressions;
using Microsoft.Web.WebView2.WinForms;
using Microsoft.Web.WebView2.Core;

class RoomWindow : Form
{
    const string ProfileUrl = "https://www.douyin.com/user/self?from_tab_name=main";
    static readonly Color Accent = Color.FromArgb(100, 223, 205);
    static readonly Color Dark = Color.FromArgb(16, 20, 30);
    static readonly Color ButtonColor = Color.FromArgb(37, 44, 59);
    readonly WebView2 web = new WebView2();
    readonly Label note = new Label();
    readonly Button board;
    readonly CheckBox interactionOnly = new CheckBox();
    readonly bool self;
    readonly string fixedRoom;
    string currentRoom;
    string quietScriptId;
    bool connected;
    bool boardOpen;
    ulong navigation;
    readonly StreamWriter output = new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)) { AutoFlush = true };

    public RoomWindow(string number, bool showBoard)
    {
        self = number == "--self";
        fixedRoom = self ? "" : number;
        Text = "抖音看播 · 只读互动 · 静音";
        BackColor = Dark;
        Font = new Font("Microsoft YaHei UI", 10);
        MinimumSize = new Size(Font.Height * 28, Font.Height * 14);
        Width = Screen.PrimaryScreen.WorkingArea.Width * 85 / 100;
        Height = Screen.PrimaryScreen.WorkingArea.Height * 85 / 100;
        StartPosition = FormStartPosition.CenterScreen;
        web.Dock = DockStyle.Fill;
        var header = new Panel { Dock = DockStyle.Top, Height = Font.Height * 2 + 8, Padding = new Padding(6, 4, 6, 4) };
        note.Dock = DockStyle.Fill;
        note.Padding = new Padding(14, 0, 8, 0);
        note.AutoEllipsis = true;
        note.TextAlign = ContentAlignment.MiddleLeft;
        note.ForeColor = Accent;
        note.Text = self ? "正在打开个人主页…" : "正在打开抖音直播页…";
        header.Controls.Add(note);
        interactionOnly.Text = "仅收互动";
        interactionOnly.Checked = true;
        interactionOnly.Enabled = false;
        interactionOnly.ForeColor = Accent;
        interactionOnly.Dock = DockStyle.Left;
        interactionOnly.Padding = new Padding(12, 0, 0, 0);
        interactionOnly.Width = Font.Height * 6;
        interactionOnly.Cursor = Cursors.Hand;
        interactionOnly.CheckedChanged += ChangePlayback;
        header.Controls.Add(interactionOnly);
        header.Controls.Add(Tool("刷新", "refresh", 3));
        if (self) header.Controls.Add(Tool("个人主页", "profile", 5));
        board = Tool("打开单屏看板", "board", 7);
        board.Dock = DockStyle.Right;
        board.Enabled = false;
        if (showBoard) header.Controls.Add(board);
        Controls.Add(web);
        Controls.Add(header);
        Shown += Start;
    }

    Button Tool(string text, string command, int width)
    {
        var button = new Button {
            Text = text, Dock = DockStyle.Left, Width = Font.Height * width,
            FlatStyle = FlatStyle.Flat, BackColor = ButtonColor, ForeColor = Color.White,
            Cursor = Cursors.Hand
        };
        button.FlatAppearance.BorderColor = Dark;
        button.Click += (s, e) => Command(command);
        return button;
    }

    static bool Official(string address, out Uri uri)
    {
        return Uri.TryCreate(address, UriKind.Absolute, out uri) && uri.Scheme == "https"
            && uri.IsDefaultPort && uri.UserInfo.Length == 0
            && (uri.Host == "douyin.com" || uri.Host.EndsWith(".douyin.com", StringComparison.Ordinal));
    }

    static string RoomNumber(string address)
    {
        Uri uri;
        if (!Official(address, out uri) || uri.Host != "live.douyin.com") return "";
        return Regex.Match(uri.AbsolutePath, @"^/([0-9]{1,24})/?\z").Groups[1].Value;
    }

    // 只读取直播页本身加载的公开表情目录。无需额外调用接口或处理浏览器登录信息。
    static Dictionary<string, string> ReadPalette(string json)
    {
        var result = new Dictionary<string, string>();
        var parser = new JavaScriptSerializer { RecursionLimit = 20 };
        var body = parser.DeserializeObject(json) as Dictionary<string, object>;
        object list;
        if (body == null || !body.TryGetValue("emoji_list", out list) || !(list is object[]))
            return result;
        foreach (object item in (object[])list) {
            if (result.Count >= 480) break;
            var row = item as Dictionary<string, object>;
            object name, icon, links;
            if (row == null || !row.TryGetValue("display_name", out name) || !(name is string)
                || !Regex.IsMatch((string)name, @"^\[[^\[\]\s]{1,40}\]\z")
                || !row.TryGetValue("emoji_url", out icon)) continue;
            var image = icon as Dictionary<string, object>;
            if (image == null || !image.TryGetValue("url_list", out links) || !(links is object[])) continue;
            foreach (object link in (object[])links) {
                string address = link as string;
                Uri uri;
                if (String.IsNullOrEmpty(address) || address.Length > 2048 ||
                    !Uri.TryCreate(address, UriKind.Absolute, out uri) || uri.Scheme != "https" ||
                    !uri.IsDefaultPort || uri.UserInfo.Length > 0 || uri.Fragment.Length > 0 ||
                    !uri.Host.EndsWith(".douyinpic.com", StringComparison.Ordinal)) continue;
                result[(string)name] = address;
                break;
            }
        }
        return result;
    }

    void WatchPalette(CoreWebView2 core)
    {
        core.WebResourceResponseReceived += async (s, e) => {
            string room = currentRoom;
            Uri uri;
            if (String.IsNullOrEmpty(room)) return;
            string address = e.Request.Uri;
            if (address.IndexOf("/aweme/v1/web/emoji/list", StringComparison.Ordinal) < 0 || !Official(address, out uri)
                || uri.Host != "live.douyin.com" || uri.AbsolutePath.TrimEnd('/') != "/aweme/v1/web/emoji/list"
                || e.Response.StatusCode != 200) return;
            ulong page = navigation;
            try {
                Dictionary<string, string> items;
                using (var stream = await e.Response.GetContentAsync())
                using (var reader = new StreamReader(stream, Encoding.UTF8)) {
                    var buffer = new char[1024 * 1024];
                    int count = await reader.ReadBlockAsync(buffer, 0, buffer.Length);
                    if (count == 0 || count >= buffer.Length) return;
                    items = await System.Threading.Tasks.Task.Run(() => ReadPalette(new string(buffer, 0, count)));
                }
                if (IsDisposed || Disposing || page != navigation || currentRoom != room || items.Count == 0)
                    return;
                var json = new JavaScriptSerializer();
                // 目录有单独的宿主管道消息，不让它触发已连接、评论计数或礼物提醒。
                Send(json.Serialize(new { palette = items }));
                core.PostWebMessageAsJson(json.Serialize(new { knownStickers = items.Keys }));
            } catch (Exception) {
                // 目录不可用或网页切换时，继续使用推送图片和正文中的表情映射。
            }
        };
    }

    async System.Threading.Tasks.Task ApplyPlayback(CoreWebView2 core)
    {
        if (interactionOnly.Checked && quietScriptId == null) {
            using (var file = typeof(RoomWindow).Assembly.GetManifestResourceStream("quiet.js"))
            using (var reader = new StreamReader(file, Encoding.UTF8))
                quietScriptId = await core.AddScriptToExecuteOnDocumentCreatedAsync(reader.ReadToEnd());
        } else if (!interactionOnly.Checked && quietScriptId != null) {
            core.RemoveScriptToExecuteOnDocumentCreated(quietScriptId);
            quietScriptId = null;
        }
    }

    async void ChangePlayback(object sender, EventArgs args)
    {
        if (!interactionOnly.Enabled || Disposing || IsDisposed) return;
        interactionOnly.Enabled = false;
        try {
            var core = web.CoreWebView2;
            await ApplyPlayback(core);
            // 重新加载同一房间才能停止已经开始的下载，并在恢复时还原网页播放器。
            if (!IsDisposed && !Disposing && RoomNumber(core.Source).Length > 0) core.Reload();
        } catch (Exception) {
            if (IsDisposed || Disposing) return;
            interactionOnly.Checked = quietScriptId != null;
            note.Text = "切换播放模式失败，请刷新网页。";
        } finally {
            if (!IsDisposed && !Disposing) interactionOnly.Enabled = true;
        }
    }

    // 拉流常走 Fetch/XHR，不能仅依赖浏览器的 Media 分类。
    // 只检查请求主机和路径，不记录地址、签名或请求头。
    static bool IsLiveMedia(string address)
    {
        Uri uri;
        if (!Uri.TryCreate(address, UriKind.Absolute, out uri)
            || (uri.Scheme != "https" && uri.Scheme != "http")) return false;
        string path = uri.AbsolutePath;
        bool pull = uri.Host.StartsWith("pull-", StringComparison.OrdinalIgnoreCase)
            || uri.Host.StartsWith("pull.", StringComparison.OrdinalIgnoreCase);
        if (pull && Regex.IsMatch(path, @"/stream[-_]", RegexOptions.IgnoreCase)) return true;
        if (!Regex.IsMatch(path, @"\.(flv|m3u8|mpd|m4s|ts|fmp4|mp4)\z", RegexOptions.IgnoreCase))
            return false;
        return pull || Regex.IsMatch(path, @"/(stream[-_]|live/|livecdn/)", RegexOptions.IgnoreCase);
    }

    void FilterLiveMedia(CoreWebView2 core, CoreWebView2Environment env)
    {
        foreach (string pattern in new [] { "*://pull-*", "*://pull.*", "*.flv*", "*.m3u8*", "*.mpd*",
                                           "*.m4s*", "*.ts*", "*.fmp4*", "*.mp4*" })
            core.AddWebResourceRequestedFilter(pattern, CoreWebView2WebResourceContext.All,
                CoreWebView2WebResourceRequestSourceKinds.All);
        core.WebResourceRequested += (s, e) => {
            if (!interactionOnly.Checked || String.IsNullOrEmpty(currentRoom)
                || e.ResourceContext == CoreWebView2WebResourceContext.Websocket
                || (e.Request.Method != "GET" && e.Request.Method != "HEAD")
                || !IsLiveMedia(e.Request.Uri)) return;
            e.Response = env.CreateWebResourceResponse(null, 204, "No Content",
                "Cache-Control: no-store\r\nAccess-Control-Allow-Origin: *");
        };
    }

    // 个人主页点击直播头像时，抖音会用 history.pushState 打开站内浮层。
    // 只采用本人主页明确给出的网页房间号，不携带其它参数前往标准直播页。
    static string EmbeddedRoom(string address)
    {
        Uri uri;
        if (!Official(address, out uri) || uri.Host != "www.douyin.com"
            || uri.AbsolutePath.TrimEnd('/') != "/user/self") return "";
        var values = System.Web.HttpUtility.ParseQueryString(uri.Query).GetValues("live_web_rid");
        return values != null && values.Length == 1 && Regex.IsMatch(values[0], @"^[0-9]{1,24}\z")
            ? values[0] : "";
    }

    bool Allowed(string address)
    {
        Uri uri;
        if (!Official(address, out uri)) return false;
        string destination = RoomNumber(address);
        return self || destination == "" || destination == fixedRoom;
    }

    void Send(string line)
    {
        try { output.WriteLine(line); }
        catch (IOException) { Close(); }
    }

    void Signal(string status)
    {
        Send("{\"status\":\"" + status + "\"}");
    }

    void Connected(bool value)
    {
        connected = value;
        UpdateBoardButton();
        if (value) note.Text = "直播间 " + currentRoom + "   ·   已连接   ·   " +
            (interactionOnly.Checked ? "仅收互动，预览来自直播伴侣" : "只读互动，静音");
    }

    void UpdateBoardButton()
    {
        board.Text = boardOpen ? "关闭看板" : "打开单屏看板";
        board.Enabled = boardOpen || connected;
        board.BackColor = connected && !boardOpen ? Accent : ButtonColor;
        board.ForeColor = connected && !boardOpen ? Dark : Color.White;
    }

    // 只相信 WebView2 主框架的当前地址。页面内跳转可能没有 NavigationCompleted。
    bool SyncRoom(string address)
    {
        string next = RoomNumber(address);
        if (!self && next != fixedRoom) next = "";
        if (currentRoom != next) {
            Connected(false);
            currentRoom = next;
            if (next.Length == 0) {
                Signal("profile");
                note.Text = self ? "请在抖音官网登录，再点个人头像进入直播间   ·   静音"
                                 : "当前未进入指定直播间，请检查登录状态和观看权限。";
            } else {
                Send("{\"status\":\"room\",\"room\":\"" + next + "\"}");
                note.Text = "直播间 " + next + "   ·   等待互动推送   ·   静音";
            }
        }
        return next.Length > 0;
    }

    void Command(string action)
    {
        if (IsDisposed || Disposing) return;
        if (action == "close") { Close(); return; }
        if (action == "board_open" || action == "board_closed") {
            boardOpen = action == "board_open";
            UpdateBoardButton();
            // 最小化后网页可能暂停生成表情图片。由 quiet.js 停止绘制播放器，保留评论区。
            return;
        }
        if (action == "show") {
            if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
            Show();
            Activate();
            return;
        }
        var core = web.CoreWebView2;
        if (core == null) return;
        if (action == "profile" && self) core.Navigate(ProfileUrl);
        if (action == "refresh") core.Reload();
        if (action == "board" && boardOpen) Signal("close_board");
        else if (action == "board" && SyncRoom(core.Source) && connected) Signal("board");
    }

    void ReadCommands(object state)
    {
        try {
            while (true) {
                string line = Console.In.ReadLine();
                if (line == null || line == "close") break;
                BeginInvoke(new Action<string>(Command), line);
            }
        } catch (InvalidOperationException) { return; }
          catch (IOException) { }
        try { BeginInvoke(new Action(Close)); }
        catch (InvalidOperationException) { }
    }

    static string PageMessage(string json)
    {
        if (String.IsNullOrEmpty(json) || json.Length > 32768) return null;
        if (Regex.IsMatch(json, "^\\{\"status\":\"(ready|connected|disconnected|decode_error)\"\\}\\z"))
            return json;
        // 必须是唯一的 event 对象，防止夹带顶层 board、profile、room 等宿主指令。
        if (!json.StartsWith("{\"event\":{", StringComparison.Ordinal)) return null;
        try {
            var parser = new JavaScriptSerializer { RecursionLimit = 32 };
            var data = parser.DeserializeObject(json) as Dictionary<string, object>;
            if (data == null || data.Count != 1 || !(data["event"] is Dictionary<string, object>))
                return null;
            return json.Replace("\r", "").Replace("\n", "");
        } catch (ArgumentException) { return null; }
          catch (InvalidOperationException) { return null; }
          catch (FormatException) { return null; }
          catch (OverflowException) { return null; }
    }

    async void Start(object sender, EventArgs args)
    {
        try {
            // 先读完脚本，避免初始化失败时父进程仍在等待管道可写。
            string js = Console.In.ReadLine();
            if (String.IsNullOrEmpty(js)) { Close(); return; }
            ThreadPool.QueueUserWorkItem(ReadCommands);
            // 本机专用配置与浏览器、数字房间的临时会话隔离，登录完全交给官网处理。
            string dir = self
                ? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                               "LiveRemote", "DouyinWebView")
                : Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "private-view");
            var env = await CoreWebView2Environment.CreateAsync(null, dir);
            if (IsDisposed || Disposing) return;
            var options = env.CreateCoreWebView2ControllerOptions();
            options.IsInPrivateModeEnabled = !self;
            await web.EnsureCoreWebView2Async(env, options);
            if (IsDisposed || Disposing) return;
            var core = web.CoreWebView2;
            core.IsMuted = true;
            FilterLiveMedia(core, env);
            if (board.Parent != null) WatchPalette(core);
            core.Settings.IsPasswordAutosaveEnabled = false;
            core.Settings.IsGeneralAutofillEnabled = false;
            core.LaunchingExternalUriScheme += (s, e) => e.Cancel = true;
            core.NewWindowRequested += (s, e) => {
                e.Handled = true;
                string address = e.Uri;
                if (e.IsUserInitiated && Allowed(address))
                    BeginInvoke(new Action(() => core.Navigate(address)));
            };
            core.PermissionRequested += (s, e) => e.State = CoreWebView2PermissionState.Deny;
            core.DownloadStarting += (s,e) => e.Cancel = true;
            core.NavigationStarting += (s, e) => {
                if (!Allowed(e.Uri)) {
                    e.Cancel = true;
                    return;
                }
                navigation = e.NavigationId;
                if (connected) Signal("disconnected");
                Connected(false);
                note.Text = "正在打开抖音页面…";
            };
            core.SourceChanged += (s, e) => {
                string number = self ? EmbeddedRoom(core.Source) : "";
                if (number.Length == 0) {
                    SyncRoom(core.Source);
                    return;
                }
                note.Text = "正在打开个人主页中的直播间…";
                BeginInvoke(new Action(() => {
                    if (!IsDisposed && !Disposing && EmbeddedRoom(core.Source) == number)
                        core.Navigate("https://live.douyin.com/" + number);
                }));
            };
            core.NavigationCompleted += (s, e) => {
                if (navigation != e.NavigationId) return;
                bool inRoom = SyncRoom(core.Source);
                if (e.IsSuccess && inRoom) {
                    if (!connected) note.Text = "直播间 " + currentRoom + "   ·   等待互动推送   ·   如需登录请在官网扫码";
                    Signal("page");
                } else if (e.IsSuccess && self) {
                    note.Text = "登录后点个人头像进入直播间   ·   仅本机记住登录状态   ·   静音";
                } else {
                    // Python 收到 not_in_room 会释放会话。刷新同一房间也需要重新通知房间号。
                    currentRoom = "";
                    Connected(false);
                    note.Text = "未进入直播间，请检查网络、登录状态和观看权限后刷新。";
                    Signal("not_in_room");
                }
            };
            core.WebMessageReceived += (s, e) => {
                if (!SyncRoom(core.Source) || RoomNumber(e.Source) != currentRoom) return;
                string json = PageMessage(e.WebMessageAsJson);
                if (json == null) return;
                Send(json);
                // 断线后仍可能收到网页的表情补图，恢复连接只认推送通道的明确通知。
                if (!connected && json == "{\"status\":\"connected\"}")
                    Connected(true);
                if (json == "{\"status\":\"disconnected\"}") {
                    Connected(false);
                    note.Text = "推送已断开，等待网页重连。如未恢复，请按 F5 刷新。";
                }
            };
            await core.AddScriptToExecuteOnDocumentCreatedAsync(Encoding.UTF8.GetString(Convert.FromBase64String(js)));
            if (IsDisposed || Disposing) return;
            await ApplyPlayback(core);
            if (IsDisposed || Disposing) return;
            interactionOnly.Enabled = true;
            core.Navigate(self ? ProfileUrl : "https://live.douyin.com/" + fixedRoom);
        } catch (Exception ex) {
            if (IsDisposed || Disposing) return;
            note.Text = "窗口初始化失败 " + ex.GetType().Name;
            Signal("init_error");
            Close();
        }
    }

    [STAThread]
    static void Main(string[] args)
    {
        if (args.Length < 1 || args.Length > 2 ||
            (args[0] != "--self" && !Regex.IsMatch(args[0], @"^[0-9]{1,24}\z"))) return;
        if (args.Length == 2 && args[1] != "--board") return;
        Application.EnableVisualStyles();
        Application.Run(new RoomWindow(args[0], args.Length == 2));
    }
}
