// StreamClipperSetup.exe — установщик: скачивает программу с GitHub, распаковывает и запускает УСТАНОВКА.bat
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Text;
using System.Threading;
using System.Windows.Forms;

class Setup : Form
{
    const string ZIP_URL = "https://github.com/Exzo111/twitch-narezki-hz/archive/refs/heads/main.zip";
    TextBox pathBox;
    Button browse, go;
    ProgressBar bar;
    Label status;
    bool finished;

    static readonly Color BG = Color.FromArgb(17, 17, 19), CARD = Color.FromArgb(27, 27, 31),
        INK = Color.FromArgb(237, 237, 239), MUTE = Color.FromArgb(154, 154, 161), VIOLET = Color.FromArgb(124, 108, 255);

    Setup()
    {
        Text = "Установка StreamClipper";
        try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }
        ClientSize = new Size(560, 300);
        FormBorderStyle = FormBorderStyle.FixedSingle;
        MaximizeBox = false;
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = BG; ForeColor = INK;
        Font = new Font("Segoe UI", 10f);

        var title = new Label { Text = "StreamClipper", Font = new Font("Segoe UI Semibold", 20f), AutoSize = true, Location = new Point(92, 22) };
        try
        {
            var st = typeof(Setup).Assembly.GetManifestResourceStream("logo.png");
            if (st != null) Controls.Add(new PictureBox { Image = Image.FromStream(st), SizeMode = PictureBoxSizeMode.Zoom, Size = new Size(52, 52), Location = new Point(30, 18) });
        }
        catch { }
        var sub = new Label { Text = "Нарезки Twitch-стримов для TikTok. Куда установить:", ForeColor = MUTE, AutoSize = true, Location = new Point(94, 62) };
        pathBox = new TextBox { Text = @"C:\StreamClipper", Location = new Point(32, 100), Width = 390, BackColor = CARD, ForeColor = INK, BorderStyle = BorderStyle.FixedSingle };
        browse = Btn("Выбрать…", new Point(432, 98), 96, false);
        browse.Click += delegate {
            using (var d = new FolderBrowserDialog { Description = "Папка для StreamClipper" })
                if (d.ShowDialog() == DialogResult.OK) pathBox.Text = Path.Combine(d.SelectedPath, "StreamClipper");
        };
        var hint = new Label { Text = "Лучше путь только из английских букв и без пробелов. Нужно ~10 ГБ места.", ForeColor = MUTE, Font = new Font("Segoe UI", 8.5f), AutoSize = true, Location = new Point(30, 132) };
        bar = new ProgressBar { Location = new Point(32, 170), Width = 496, Height = 10, Style = ProgressBarStyle.Continuous };
        status = new Label { Text = "", ForeColor = MUTE, AutoSize = false, Width = 496, Height = 40, Location = new Point(30, 188) };
        go = Btn("Установить", new Point(368, 240), 160, true);
        go.Click += delegate { if (finished) Close(); else Start(); };
        Controls.AddRange(new Control[] { title, sub, pathBox, browse, hint, bar, status, go });
        AcceptButton = go;
    }

    Button Btn(string text, Point at, int w, bool main)
    {
        var b = new Button { Text = text, Location = at, Width = w, Height = main ? 40 : 28, FlatStyle = FlatStyle.Flat,
            BackColor = main ? VIOLET : CARD, ForeColor = Color.White, Cursor = Cursors.Hand };
        b.FlatAppearance.BorderColor = main ? VIOLET : Color.FromArgb(44, 44, 50);
        if (main) b.Font = new Font("Segoe UI Semibold", 11f);
        return b;
    }

    void Say(string t, int p)
    {
        BeginInvoke((MethodInvoker)delegate { status.Text = t; if (p >= 0) bar.Value = Math.Min(100, p); });
    }

    void Start()
    {
        string dir = pathBox.Text.Trim();
        if (dir.Length < 4 || !Path.IsPathRooted(dir)) { MessageBox.Show("Укажи полный путь к папке, например C:\\StreamClipper"); return; }
        foreach (char c in dir)
            if (c > 127)
            {
                if (MessageBox.Show("В пути есть русские буквы. Некоторые библиотеки с этим капризничают.\nВсё равно ставить сюда?", "StreamClipper",
                        MessageBoxButtons.YesNo, MessageBoxIcon.Warning) != DialogResult.Yes) return;
                break;
            }
        go.Enabled = browse.Enabled = pathBox.Enabled = false;
        go.Text = "Устанавливаю…";
        new Thread(() => Work(dir)) { IsBackground = true }.Start();
    }

    void Work(string dir)
    {
        try
        {
            ServicePointManager.SecurityProtocol = (SecurityProtocolType)3072; // TLS 1.2
            Directory.CreateDirectory(dir);
            string zip = Path.Combine(Path.GetTempPath(), "streamclipper_setup.zip");
            Say("Скачиваю программу с GitHub…", 0);
            using (var wc = new WebClient())
            {
                wc.Headers.Add("User-Agent", "StreamClipperSetup");
                var done = new ManualResetEvent(false);
                Exception err = null;
                wc.DownloadProgressChanged += (s, e) => Say("Скачиваю программу с GitHub… " + (e.BytesReceived / 1024) + " КБ", e.ProgressPercentage > 0 ? e.ProgressPercentage / 2 : -1);
                wc.DownloadFileCompleted += (s, e) => { err = e.Error; done.Set(); };
                wc.DownloadFileAsync(new Uri(ZIP_URL), zip);
                done.WaitOne();
                if (err != null) throw new Exception("Не скачалось: " + err.Message);
            }
            Say("Распаковываю…", 55);
            using (var a = ZipFile.Open(zip, ZipArchiveMode.Read, Encoding.UTF8)) // GitHub не ставит флаг UTF-8 у имён
            {
                foreach (var e in a.Entries)
                {
                    int slash = e.FullName.IndexOf('/');
                    if (slash < 0) continue;
                    string rel = e.FullName.Substring(slash + 1).Replace('/', Path.DirectorySeparatorChar);
                    if (rel.Length == 0) continue;
                    string target = Path.Combine(dir, rel);
                    if (e.FullName.EndsWith("/")) { Directory.CreateDirectory(target); continue; }
                    // свои настройки не трогаем при переустановке
                    if (rel.Equals("config.json", StringComparison.OrdinalIgnoreCase) && File.Exists(target)) continue;
                    if (rel.EndsWith("StreamClipperSetup.exe", StringComparison.OrdinalIgnoreCase)) continue;
                    Directory.CreateDirectory(Path.GetDirectoryName(target));
                    e.ExtractToFile(target, true);
                }
            }
            try { File.Delete(zip); } catch { }
            Say("Ставлю Python, Whisper и FFmpeg в отдельном окне. Это 5–15 минут, не закрывай его.", 65);
            var psi = new ProcessStartInfo("cmd.exe", "/c \"\"" + Path.Combine(dir, "УСТАНОВКА.bat") + "\"\"")
            {
                WorkingDirectory = dir, UseShellExecute = false
            };
            psi.EnvironmentVariables["SC_FROM_SETUP"] = "1";
            var p = Process.Start(psi);
            p.WaitForExit();
            if (p.ExitCode != 0) throw new Exception("Установка в чёрном окне закончилась с ошибкой. Пришли текст из того окна.");
            Say("Готово! StreamClipper на рабочем столе и уже открывается.", 100);
            BeginInvoke((MethodInvoker)delegate {
                go.Text = "Закрыть"; go.Enabled = true; finished = true;
            });
        }
        catch (Exception ex)
        {
            Say("Ошибка: " + ex.Message, -1);
            BeginInvoke((MethodInvoker)delegate { go.Text = "Ещё раз"; go.Enabled = browse.Enabled = pathBox.Enabled = true; });
        }
    }

    [STAThread]
    static void Main()
    {
        Application.EnableVisualStyles();
        Application.Run(new Setup());
    }
}
