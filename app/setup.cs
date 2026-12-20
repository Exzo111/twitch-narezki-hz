// StreamClipperSetup.exe — установщик без чёрных окон: сам качает программу, свой переносной Python,
// библиотеки, FFmpeg и TwitchDownloader, делает ярлык и запускает StreamClipper. В Windows ничего не ставит.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;

class Setup : Form
{
    const string REPO = "Exzo111/twitch-narezki-hz";
    const string ZIP_URL = "https://github.com/" + REPO + "/archive/refs/heads/main.zip";
    const string PY_URL = "https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip";
    const string GETPIP_URL = "https://bootstrap.pypa.io/get-pip.py";
    const string FFMPEG_URL = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip";
    const string TDL_API = "https://api.github.com/repos/lay295/TwitchDownloader/releases/latest";

    TextBox pathBox, logBox;
    Button browse, go, more;
    ProgressBar bar;
    Label status, detail;
    bool finished;
    string dir;
    StreamWriter logFile;

    static readonly Color BG = Color.FromArgb(17, 17, 19), CARD = Color.FromArgb(27, 27, 31),
        INK = Color.FromArgb(237, 237, 239), MUTE = Color.FromArgb(154, 154, 161), VIOLET = Color.FromArgb(124, 108, 255);

    Setup()
    {
        Text = "Установка StreamClipper";
        try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }
        ClientSize = new Size(600, 330);
        FormBorderStyle = FormBorderStyle.FixedSingle;
        MaximizeBox = false;
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = BG; ForeColor = INK;
        Font = new Font("Segoe UI", 10f);

        try
        {
            var st = typeof(Setup).Assembly.GetManifestResourceStream("logo.png");
            if (st != null) Controls.Add(new PictureBox { Image = Image.FromStream(st), SizeMode = PictureBoxSizeMode.Zoom, Size = new Size(52, 52), Location = new Point(30, 18) });
        }
        catch { }
        var title = new Label { Text = "StreamClipper", Font = new Font("Segoe UI Semibold", 20f), AutoSize = true, Location = new Point(92, 18) };
        var sub = new Label { Text = "Нарезки Twitch-стримов для TikTok. Куда установить:", ForeColor = MUTE, AutoSize = true, Location = new Point(94, 58) };
        pathBox = new TextBox { Text = @"C:\StreamClipper", Location = new Point(32, 96), Width = 430, BackColor = CARD, ForeColor = INK, BorderStyle = BorderStyle.FixedSingle };
        browse = Btn("Выбрать…", new Point(472, 94), 96, false);
        browse.Click += delegate {
            using (var d = new FolderBrowserDialog { Description = "Папка для StreamClipper" })
                if (d.ShowDialog() == DialogResult.OK) pathBox.Text = Path.Combine(d.SelectedPath, "StreamClipper");
        };
        var hint = new Label { Text = "Всё ставится в эту папку — в Windows ничего не устанавливается. Нужно 3–5 ГБ и интернет.", ForeColor = MUTE, Font = new Font("Segoe UI", 8.5f), AutoSize = true, Location = new Point(30, 126) };
        bar = new ProgressBar { Location = new Point(32, 162), Width = 536, Height = 10, Style = ProgressBarStyle.Continuous, Maximum = 1000 };
        status = new Label { Text = "", AutoSize = false, Width = 536, Height = 22, Location = new Point(30, 180), Font = new Font("Segoe UI Semibold", 10f) };
        detail = new Label { Text = "", ForeColor = MUTE, AutoSize = false, Width = 536, Height = 40, Location = new Point(30, 204), Font = new Font("Segoe UI", 8.5f) };
        more = Btn("Подробности", new Point(32, 276), 120, false);
        more.Visible = false;
        more.Click += delegate { ToggleLog(); };
        go = Btn("Установить", new Point(408, 270), 160, true);
        go.Click += delegate { if (finished) Close(); else Start(); };
        logBox = new TextBox { Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical, Location = new Point(32, 330), Width = 536, Height = 200,
            BackColor = Color.FromArgb(11, 11, 13), ForeColor = MUTE, BorderStyle = BorderStyle.FixedSingle, Font = new Font("Consolas", 8.5f), Visible = false };
        Controls.AddRange(new Control[] { title, sub, pathBox, browse, hint, bar, status, detail, more, go, logBox });
        AcceptButton = go;
    }

    void ToggleLog()
    {
        logBox.Visible = !logBox.Visible;
        ClientSize = new Size(600, logBox.Visible ? 550 : 330);
    }

    Button Btn(string text, Point at, int w, bool main)
    {
        var b = new Button { Text = text, Location = at, Width = w, Height = main ? 40 : 28, FlatStyle = FlatStyle.Flat,
            BackColor = main ? VIOLET : CARD, ForeColor = Color.White, Cursor = Cursors.Hand };
        b.FlatAppearance.BorderColor = main ? VIOLET : Color.FromArgb(44, 44, 50);
        if (main) b.Font = new Font("Segoe UI Semibold", 11f);
        return b;
    }

    // ---------- вывод ----------
    double stepFrom, stepTo;

    void Step(string text, double from, double to)
    {
        stepFrom = from; stepTo = to;
        Ui(delegate { status.Text = text; detail.Text = ""; bar.Value = Math.Max(bar.Value, (int)(from * 1000)); });
        Log("== " + text);
    }

    void Sub(double k, string text)
    {
        int v = k < 0 ? -1 : (int)((stepFrom + (stepTo - stepFrom) * Math.Min(1, k)) * 1000);
        Ui(delegate { if (v > bar.Value) bar.Value = Math.Min(1000, v); if (text != null) detail.Text = text; });
    }

    void Log(string line)
    {
        try { if (logFile != null) { lock (logFile) { logFile.WriteLine(line); logFile.Flush(); } } } catch { }
        Ui(delegate {
            if (logBox.TextLength > 60000) logBox.Text = logBox.Text.Substring(30000);
            logBox.AppendText(line + "\r\n");
        });
    }

    void Ui(MethodInvoker m) { try { if (IsHandleCreated) BeginInvoke(m); } catch { } }

    // ---------- запуск ----------
    void Start()
    {
        dir = pathBox.Text.Trim();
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
        more.Visible = true;
        bar.Value = 0;
        new Thread(Work) { IsBackground = true }.Start();
    }

    void Work()
    {
        try
        {
            ServicePointManager.SecurityProtocol = (SecurityProtocolType)3072; // TLS 1.2
            Directory.CreateDirectory(dir);
            string logPath = Path.Combine(dir, "setup.log");
            if (File.Exists(logPath)) File.SetAttributes(logPath, FileAttributes.Normal);
            logFile = new StreamWriter(logPath, false, new UTF8Encoding(false));
            string tmp = Path.Combine(dir, "_setup_tmp");
            Directory.CreateDirectory(tmp);

            // 1. сама программа
            Step("Скачиваю программу…", 0.0, 0.04);
            string zip = Path.Combine(tmp, "app.zip");
            Download(ZIP_URL, zip);
            ExtractRepo(zip, dir);

            // 2. свой Python в папке программы
            string py = Path.Combine(dir, "python");
            string pyExe = Path.Combine(py, "python.exe");
            if (!File.Exists(pyExe))
            {
                Step("Скачиваю Python (только для программы)…", 0.04, 0.08);
                string pz = Path.Combine(tmp, "python.zip");
                Download(PY_URL, pz);
                Directory.CreateDirectory(py);
                using (var a = ZipFile.OpenRead(pz)) a.ExtractToDirectory(py);
            }
            // разрешаем библиотеки и папку app (у переносного Python пути заданы в файле ._pth)
            foreach (var pth in Directory.GetFiles(py, "python*._pth"))
                File.WriteAllText(pth, "python311.zip\r\n.\r\nLib\\site-packages\r\n..\\app\r\nimport site\r\n", Encoding.ASCII);
            Directory.CreateDirectory(Path.Combine(py, "Lib", "site-packages"));

            if (!File.Exists(Path.Combine(py, "Scripts", "pip.exe")))
            {
                Step("Готовлю установщик библиотек…", 0.08, 0.11);
                string gp = Path.Combine(tmp, "get-pip.py");
                Download(GETPIP_URL, gp);
                Run(pyExe, "\"" + gp + "\" --no-warn-script-location --disable-pip-version-check", null);
            }

            // 3. библиотеки — самое долгое. Нет видеокарты NVIDIA — её библиотеки (~2 ГБ) не качаем
            string req = Path.Combine(dir, "app", "requirements.txt");
            bool nvidia = File.Exists(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "nvcuda.dll"));
            if (!nvidia)
            {
                var keep = new List<string>();
                foreach (var l in File.ReadAllLines(req))
                    if (!l.Trim().StartsWith("nvidia-", StringComparison.OrdinalIgnoreCase)) keep.Add(l);
                req = Path.Combine(tmp, "requirements.txt");
                File.WriteAllLines(req, keep.ToArray());
                Log("видеокарты NVIDIA нет — библиотеки CUDA пропускаю");
            }
            Step(nvidia ? "Скачиваю библиотеки: Whisper, OpenCV, CUDA для видеокарты… (5–15 минут)"
                        : "Скачиваю библиотеки: Whisper, OpenCV… (3–8 минут)", 0.11, 0.80);
            try { PipInstall(pyExe, req, "raw"); }
            catch (Exception ex)
            {
                if (ex.Message.IndexOf("invalid choice", StringComparison.OrdinalIgnoreCase) < 0) throw;
                PipInstall(pyExe, req, "off"); // старый pip без процентов
            }

            // 4. FFmpeg
            string ff = Path.Combine(dir, "tools", "ffmpeg", "bin", "ffmpeg.exe");
            if (!File.Exists(ff))
            {
                Step("Скачиваю FFmpeg…", 0.80, 0.90);
                string fz = Path.Combine(tmp, "ffmpeg.zip");
                Download(FFMPEG_URL, fz);
                Sub(0.97, "Распаковываю…");
                string ftmp = Path.Combine(tmp, "ff");
                if (Directory.Exists(ftmp)) Directory.Delete(ftmp, true);
                using (var a = ZipFile.OpenRead(fz)) a.ExtractToDirectory(ftmp);
                var sub = Directory.GetDirectories(ftmp)[0];
                string dest = Path.Combine(dir, "tools", "ffmpeg");
                if (Directory.Exists(dest)) Directory.Delete(dest, true);
                Directory.CreateDirectory(Path.Combine(dir, "tools"));
                Directory.Move(sub, dest);
                try { File.Delete(Path.Combine(dest, "bin", "ffplay.exe")); } catch { } // плеер не нужен, −150 МБ
            }

            // 5. TwitchDownloader (чат); не вышло — не страшно, моменты будут искаться по звуку
            if (!File.Exists(Path.Combine(dir, "tools", "TwitchDownloaderCLI.exe")))
            {
                Step("Скачиваю TwitchDownloader для чата…", 0.90, 0.95);
                try
                {
                    string json = GetText(TDL_API);
                    var m = Regex.Match(json, "\"browser_download_url\"\\s*:\\s*\"([^\"]*CLI[^\"]*Windows-x64[^\"]*\\.zip)\"");
                    if (m.Success)
                    {
                        string tz = Path.Combine(tmp, "tdl.zip");
                        Download(m.Groups[1].Value, tz);
                        using (var a = ZipFile.OpenRead(tz))
                            foreach (var e in a.Entries)
                                if (e.Name.Length > 0) e.ExtractToFile(Path.Combine(dir, "tools", e.Name), true);
                    }
                }
                catch (Exception ex) { Log("TwitchDownloader не скачался: " + ex.Message); }
            }

            // 6. шрифт, папки, ярлык
            Step("Делаю ярлык…", 0.95, 1.0);
            Directory.CreateDirectory(Path.Combine(dir, "fonts"));
            Directory.CreateDirectory(Path.Combine(dir, "фоны"));
            Directory.CreateDirectory(Path.Combine(dir, "готовые_ролики"));
            try
            {
                string font = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Fonts), "ariblk.ttf");
                if (File.Exists(font)) File.Copy(font, Path.Combine(dir, "fonts", "ariblk.ttf"), true);
            }
            catch { }
            string exe = BuildLauncher();
            MakeShortcut(exe);
            try { Directory.Delete(tmp, true); } catch { }
            // служебное прячем: в папке видно только StreamClipper.exe, ролики и фоны
            foreach (var n in new[] { ".venv", "app", "fonts", "python", "temp", "tools", "relay", ".gitattributes", ".gitignore",
                                      "config.json", "README.md", "НАРЕЗАТЬ_ПОСЛЕДНИЙ_СТРИМ.bat", "ОБНОВИТЬ.bat",
                                      "СЛЕДИТЬ_ЗА_СТРИМАМИ.bat", "УСТАНОВКА.bat", "ИНСТРУКЦИЯ.txt", "setup.log" })
            {
                string p = Path.Combine(dir, n);
                try
                {
                    if (Directory.Exists(p)) new DirectoryInfo(p).Attributes |= FileAttributes.Hidden;
                    else if (File.Exists(p)) File.SetAttributes(p, File.GetAttributes(p) | FileAttributes.Hidden);
                }
                catch { }
            }

            Ui(delegate { bar.Value = 1000; status.Text = "Готово! StreamClipper на рабочем столе."; detail.Text = "При первой нарезке программа скачает модель распознавания речи (~1,5 ГБ)."; });
            Log("== готово");
            try
            {
                if (File.Exists(exe)) Process.Start(new ProcessStartInfo(exe) { WorkingDirectory = dir, UseShellExecute = true });
                else Process.Start(new ProcessStartInfo(Path.Combine(dir, "python", "pythonw.exe"), "\"" + Path.Combine(dir, "app", "gui.py") + "\"") { WorkingDirectory = dir, UseShellExecute = false });
            }
            catch (Exception ex) { Log("Не запустилась: " + ex.Message); }
            Ui(delegate { go.Text = "Закрыть"; go.Enabled = true; finished = true; });
        }
        catch (Exception ex)
        {
            Log("ОШИБКА: " + ex);
            Ui(delegate {
                status.Text = "Ошибка: " + ex.Message;
                detail.Text = "Нажми «Ещё раз». Если не помогло — пришли файл setup.log из папки программы.";
                go.Text = "Ещё раз"; go.Enabled = browse.Enabled = pathBox.Enabled = true;
                if (!logBox.Visible) ToggleLog();
            });
        }
        finally
        {
            try { if (logFile != null) logFile.Close(); } catch { }
            logFile = null;
        }
    }

    // ---------- скачивание ----------
    void Download(string url, string path)
    {
        Log("скачиваю " + url);
        for (int attempt = 1; ; attempt++)
        {
            try
            {
                using (var wc = new WebClient())
                {
                    wc.Headers.Add("User-Agent", "StreamClipperSetup");
                    var done = new ManualResetEvent(false);
                    Exception err = null;
                    wc.DownloadProgressChanged += (s, e) => {
                        double k = e.TotalBytesToReceive > 0 ? (double)e.BytesReceived / e.TotalBytesToReceive : 0;
                        Sub(k * 0.95, (e.BytesReceived >> 20) + (e.TotalBytesToReceive > 0 ? " из " + (e.TotalBytesToReceive >> 20) : "") + " МБ");
                    };
                    wc.DownloadFileCompleted += (s, e) => { err = e.Error; done.Set(); };
                    wc.DownloadFileAsync(new Uri(url), path);
                    done.WaitOne();
                    if (err != null) throw err;
                    return;
                }
            }
            catch (Exception ex)
            {
                Log("  попытка " + attempt + ": " + ex.Message);
                if (attempt >= 3) throw new Exception("Не скачалось (" + ex.Message + "). Проверь интернет.");
                Thread.Sleep(3000);
            }
        }
    }

    string GetText(string url)
    {
        using (var wc = new WebClient())
        {
            wc.Headers.Add("User-Agent", "StreamClipperSetup");
            wc.Encoding = Encoding.UTF8;
            return wc.DownloadString(url);
        }
    }

    void ExtractRepo(string zip, string to)
    {
        using (var a = ZipFile.Open(zip, ZipArchiveMode.Read, Encoding.UTF8)) // GitHub не ставит флаг UTF-8 у имён
        {
            foreach (var e in a.Entries)
            {
                int slash = e.FullName.IndexOf('/');
                if (slash < 0) continue;
                string rel = e.FullName.Substring(slash + 1).Replace('/', Path.DirectorySeparatorChar);
                if (rel.Length == 0) continue;
                string target = Path.Combine(to, rel);
                if (e.FullName.EndsWith("/")) { Directory.CreateDirectory(target); continue; }
                if (rel.Equals("config.json", StringComparison.OrdinalIgnoreCase) && File.Exists(target)) continue; // свои настройки не трогаем
                if (rel.EndsWith(".exe", StringComparison.OrdinalIgnoreCase) && rel.IndexOf(Path.DirectorySeparatorChar) < 0) continue;
                Directory.CreateDirectory(Path.GetDirectoryName(target));
                if (File.Exists(target)) File.SetAttributes(target, FileAttributes.Normal); // скрытый файл иначе не перезаписать
                e.ExtractToFile(target, true);
            }
        }
    }

    // ---------- процессы без окна ----------
    void Run(string exe, string args, Action<string> onLine)
    {
        Log("> " + exe + " " + args);
        var psi = new ProcessStartInfo(exe, args)
        {
            WorkingDirectory = dir, UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardOutput = true, RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8
        };
        psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
        psi.EnvironmentVariables["PYTHONUTF8"] = "1";
        psi.EnvironmentVariables["PIP_DISABLE_PIP_VERSION_CHECK"] = "1";
        var tail = new List<string>();
        using (var p = new Process { StartInfo = psi })
        {
            DataReceivedEventHandler h = (s, e) => {
                if (e.Data == null) return;
                Log(e.Data);
                lock (tail) { tail.Add(e.Data); if (tail.Count > 15) tail.RemoveAt(0); }
                if (onLine != null) onLine(e.Data);
            };
            p.OutputDataReceived += h;
            p.ErrorDataReceived += h;
            p.Start();
            p.BeginOutputReadLine();
            p.BeginErrorReadLine();
            p.WaitForExit();
            if (p.ExitCode != 0)
            {
                string last = "";
                lock (tail) for (int i = tail.Count - 1; i >= 0; i--) if (tail[i].Trim().Length > 0) { last = tail[i].Trim(); break; }
                throw new Exception(last.Length > 0 ? last : "команда завершилась с ошибкой " + p.ExitCode);
            }
        }
    }

    void PipInstall(string pyExe, string req, string bar)
    {
        int collected = 0;
        const int EXPECTED = 70; // примерно столько пакетов со всеми зависимостями
        bool installing = false;
        string current = "";
        Run(pyExe, "-m pip install --no-cache-dir --no-warn-script-location --progress-bar " + bar + " -r \"" + req + "\"", line => {
            string l = line.Trim();
            var m = Regex.Match(l, @"^Collecting (\S+)");
            if (m.Success) { collected++; Sub(0.25 * Math.Min(1.0, collected / (double)EXPECTED), "Проверяю: " + m.Groups[1].Value); return; }
            m = Regex.Match(l, @"^Downloading (\S+)\s*\(([^)]+)\)");
            if (m.Success)
            {
                string name = Regex.Replace(m.Groups[1].Value, @"-\d.*$", "");
                current = name + " (" + m.Groups[2].Value + ")";
                Sub(0.25 + 0.6 * Math.Min(1.0, collected / (double)EXPECTED), "Качаю " + current);
                return;
            }
            m = Regex.Match(l, @"^Progress (\d+) of (\d+)");
            if (m.Success && !installing)
            {
                double a = double.Parse(m.Groups[1].Value), b = double.Parse(m.Groups[2].Value);
                if (b > 0) Sub(-1, "Качаю " + current + " — " + (int)(a * 100 / b) + "%");
                return;
            }
            if (l.StartsWith("Installing collected packages")) { installing = true; Sub(0.88, "Распаковываю библиотеки… (пара минут)"); return; }
            if (l.StartsWith("Successfully installed")) Sub(1.0, "Библиотеки готовы");
        });
    }

    // ---------- ярлык и exe ----------
    string BuildLauncher()
    {
        string exe = Path.Combine(dir, "StreamClipper.exe");
        string win = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
        string csc = Path.Combine(win, "Microsoft.NET", "Framework64", "v4.0.30319", "csc.exe");
        if (!File.Exists(csc)) csc = Path.Combine(win, "Microsoft.NET", "Framework", "v4.0.30319", "csc.exe");
        if (!File.Exists(csc)) return exe;
        try
        {
            if (File.Exists(exe)) File.Delete(exe);
            Run(csc, "/nologo /target:winexe /codepage:65001 /optimize+ /win32icon:\"" + Path.Combine(dir, "app", "icon.ico") +
                "\" /r:System.Windows.Forms.dll /out:\"" + exe + "\" \"" + Path.Combine(dir, "app", "launcher.cs") + "\"", null);
        }
        catch (Exception ex) { Log("exe не собрался: " + ex.Message); }
        return exe;
    }

    void MakeShortcut(string exe)
    {
        try
        {
            bool hasExe = File.Exists(exe);
            string target = hasExe ? exe : Path.Combine(dir, "python", "pythonw.exe");
            string args = hasExe ? "" : "\"" + Path.Combine(dir, "app", "gui.py") + "\"";
            string lnk = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "StreamClipper.lnk");
            var t = Type.GetTypeFromProgID("WScript.Shell");
            object sh = Activator.CreateInstance(t);
            object sc = t.InvokeMember("CreateShortcut", System.Reflection.BindingFlags.InvokeMethod, null, sh, new object[] { lnk });
            var st = sc.GetType();
            st.InvokeMember("TargetPath", System.Reflection.BindingFlags.SetProperty, null, sc, new object[] { target });
            st.InvokeMember("Arguments", System.Reflection.BindingFlags.SetProperty, null, sc, new object[] { args });
            st.InvokeMember("WorkingDirectory", System.Reflection.BindingFlags.SetProperty, null, sc, new object[] { dir });
            st.InvokeMember("IconLocation", System.Reflection.BindingFlags.SetProperty, null, sc,
                new object[] { (hasExe ? exe : Path.Combine(dir, "app", "icon.ico")) + ",0" });
            st.InvokeMember("Save", System.Reflection.BindingFlags.InvokeMethod, null, sc, null);
        }
        catch (Exception ex) { Log("ярлык не сделался: " + ex.Message); }
    }

    [STAThread]
    static void Main()
    {
        Application.EnableVisualStyles();
        Application.Run(new Setup());
    }
}
