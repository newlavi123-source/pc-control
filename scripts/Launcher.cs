using System;
using System.Diagnostics;
using System.IO;
using System.Net.Sockets;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Windows.Forms;

[assembly: AssemblyTitle("PC Control")]
[assembly: AssemblyProduct("PC Control")]
[assembly: AssemblyDescription("PC Control Center Launcher")]
[assembly: AssemblyCompany("PC Control")]
[assembly: AssemblyVersion("2.5.2.0")]
[assembly: AssemblyFileVersion("2.5.2.0")]

static class Program
{
    static readonly int CONTROL_PORT = GetControlPort();

    static int GetControlPort()
    {
        int value;
        return int.TryParse(Environment.GetEnvironmentVariable("PC_CONTROL_PANEL_PORT"), out value)
            && value > 0 && value <= 65535 ? value : 5055;
    }

    static bool BootstrapRuntime(string baseDir)
    {
        string script = Path.Combine(baseDir, "scripts", "bootstrap_runtime.ps1");
        if (!File.Exists(script))
        {
            MessageBox.Show(L10n.T("Неполный архив: отсутствует scripts\\bootstrap_runtime.ps1. Скачайте полный ZIP.", "Неповний архів: немає scripts\\bootstrap_runtime.ps1. Завантажте повний ZIP.", "Incomplete archive: scripts\\bootstrap_runtime.ps1 is missing. Download the full ZIP."), "PC Control");
            return false;
        }
        Application.EnableVisualStyles();
        using (Form form = new Form())
        using (TextBox output = new TextBox())
        using (System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer())
        {
            form.Text = L10n.T("PC Control — первоначальная подготовка", "PC Control — початкова підготовка", "PC Control — first-time setup");
            form.Width = 760;
            form.Height = 430;
            form.StartPosition = FormStartPosition.CenterScreen;
            output.Multiline = true;
            output.ReadOnly = true;
            output.ScrollBars = ScrollBars.Vertical;
            output.Dock = DockStyle.Fill;
            output.Text = L10n.T("Загрузка компонентов приложения. Установка Python в Windows не требуется. Пожалуйста, подождите...", "Завантаження компонентів застосунку. Встановлювати Python у Windows не потрібно. Зачекайте...", "Loading application components. Python does not need to be installed in Windows. Please wait...");
            form.Controls.Add(output);
            ProcessStartInfo info = new ProcessStartInfo();
            info.FileName = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), @"WindowsPowerShell\v1.0\powershell.exe");
            info.Arguments = "-NoProfile -ExecutionPolicy Bypass -File \"scripts\\bootstrap_runtime.ps1\"";
            info.UseShellExecute = false;
            info.CreateNoWindow = true;
            info.WorkingDirectory = baseDir;
            info.EnvironmentVariables.Remove("PSModulePath");
            try
            {
                using (Process process = Process.Start(info))
                {
                    if (process == null) return false;
                    bool success = false;
                    string log = Path.Combine(baseDir, "logs", "bootstrap.log");
                    timer.Interval = 500;
                    timer.Tick += delegate {
                        try {
                            if (File.Exists(log)) {
                                using (FileStream stream = new FileStream(log, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                                using (StreamReader reader = new StreamReader(stream, Encoding.UTF8)) { output.Text = reader.ReadToEnd(); }
                                output.SelectionStart = output.TextLength; output.ScrollToCaret();
                            }
                            if (process.HasExited) { success = process.ExitCode == 0; timer.Stop(); form.Close(); }
                        } catch (IOException) { }
                    };
                    form.FormClosing += delegate {
                        if (!process.HasExited) {
                            string taskkillExe = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "taskkill.exe");
                            ProcessStartInfo kill = new ProcessStartInfo(taskkillExe, "/PID " + process.Id + " /T /F");
                            kill.UseShellExecute = false; kill.CreateNoWindow = true;
                            using (Process killer = Process.Start(kill)) { if (killer != null) killer.WaitForExit(3000); }
                        }
                    };
                    timer.Start();
                    form.ShowDialog();
                    if (!success)
                    {
                        string detail = "";
                        try {
                            if (File.Exists(log)) {
                                string[] lines = File.ReadAllLines(log, Encoding.UTF8);
                                for (int i = lines.Length - 1; i >= 0; i--) {
                                    if (!string.IsNullOrWhiteSpace(lines[i])) { detail = L10n.T("\n\nПричина: ", "\n\nПричина: ", "\n\nReason: ") + lines[i].Trim(); break; }
                                }
                            }
                        } catch { }
                        // QA П-3: "check the connection" only when it really was the download
                        string low = detail.ToLowerInvariant();
                        bool network = low.Contains("download") || low.Contains("curl") || low.Contains("webrequest") || low.Contains("connect")
                            || low.Contains("resolve") || low.Contains("timed out") || low.Contains("sha-256") || low.Contains("pypi") || low.Contains("retries");
                        if (network)
                            MessageBox.Show(L10n.T("Подготовка не завершена. Проверьте подключение к интернету и запустите лаунчер снова. Подробности: logs\\bootstrap.log", "Підготовку не завершено. Перевірте з’єднання з інтернетом і запустіть лаунчер знову. Подробиці: logs\\bootstrap.log", "Setup did not finish. Check the internet connection and start the launcher again. Details: logs\\bootstrap.log") + detail, "PC Control", MessageBoxButtons.OK, MessageBoxIcon.Error);
                        else
                            MessageBox.Show(L10n.T("Подготовка не завершена. Подробности: logs\\bootstrap.log", "Підготовку не завершено. Подробиці: logs\\bootstrap.log", "Setup did not finish. Details: logs\\bootstrap.log") + detail, "PC Control", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    }
                    return success;
                }
            }
            catch (Exception ex) { MessageBox.Show(L10n.T("Не удалось подготовить компоненты: ", "Не вдалося підготувати компоненти: ", "Could not prepare the components: ") + ex.Message, "PC Control"); return false; }
        }
    }

    // QA L-1: small window while the interrupted update is being recovered (it restarts the launcher itself)
    static void ShowRecoveryNotice(Process proc)
    {
        try
        {
            Form f = new Form();
            f.Text = "PC Control";
            f.Width = 420; f.Height = 130;
            f.FormBorderStyle = FormBorderStyle.FixedDialog;
            f.StartPosition = FormStartPosition.CenterScreen;
            f.MaximizeBox = false; f.MinimizeBox = false; f.TopMost = true;
            Label l = new Label();
            l.Dock = DockStyle.Fill;
            l.TextAlign = System.Drawing.ContentAlignment.MiddleCenter;
            l.Text = L10n.T("Восстановление прерванного обновления…\nПрограмма запустится сама.",
                            "Відновлення перерваного оновлення…\nПрограма запуститься сама.",
                            "Recovering the interrupted update…\nThe program will start by itself.");
            f.Controls.Add(l);
            Timer t = new Timer();
            t.Interval = 500;
            DateTime until = DateTime.Now.AddMinutes(3);
            t.Tick += (s, e) => { try { if (proc == null || proc.HasExited || DateTime.Now > until) f.Close(); } catch { f.Close(); } };
            t.Start();
            Application.Run(f);
        }
        catch { }
    }
    [STAThread]
    static void Main(string[] args)
    {
        // Updater verifies the executable can load before committing a transaction.
        if (Array.IndexOf(args, "--update-self-test") >= 0) return;
        bool showUpdate = Array.IndexOf(args, "--check-update") >= 0 || Array.IndexOf(args, "-u") >= 0 || Array.IndexOf(args, "/update") >= 0;
        string baseDir = AppDomain.CurrentDomain.BaseDirectory;
        // QA П-3: the deepest file of the private Python runtime is ~110 characters below the program
        // folder; with a longer folder path native modules (PIL, cryptography, av ...) fail to load
        // and Explorer cannot even extract the ZIP (MAX_PATH 260).
        if (baseDir.TrimEnd('\\').Length > MAX_BASE_PATH)
        {
            MessageBox.Show(L10n.T(
                "Путь к папке программы слишком длинный (" + baseDir.TrimEnd('\\').Length + " символов, допустимо до " + MAX_BASE_PATH + "):\n" + baseDir + "\n\nПереместите папку PC_Control ближе к корню диска, например C:\\PC_Control, и запустите Launcher.exe оттуда.",
                "Шлях до теки програми задовгий (" + baseDir.TrimEnd('\\').Length + " символів, допустимо до " + MAX_BASE_PATH + "):\n" + baseDir + "\n\nПеремістіть теку PC_Control ближче до кореня диска, наприклад C:\\PC_Control, і запустіть Launcher.exe звідти.",
                "The program folder path is too long (" + baseDir.TrimEnd('\\').Length + " characters, up to " + MAX_BASE_PATH + " allowed):\n" + baseDir + "\n\nMove the PC_Control folder closer to the drive root, e.g. C:\\PC_Control, and start Launcher.exe there."),
                "PC Control", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        string pending = Path.Combine(baseDir, ".pccontrol-update.pending");
        if (File.Exists(pending))
        {
            // QA L-1: a marker whose update workspace is gone (or broken) blocked the launcher forever
            // ("Не удалось восстановить обновление" on every start). Recovery runs only when the workspace
            // is complete; otherwise the marker is set aside as *.invalid and the app starts normally.
            bool recoveryStarted = false;
            string reason = null;
            // QA L-1: after 3 recoveries in a row that did not finish, offer to cancel it and open the panel
            string counterFile = pending + ".attempts";
            int attempts = 0;
            try { if (File.Exists(counterFile)) int.TryParse(File.ReadAllText(counterFile).Trim(), out attempts); } catch { }
            if (attempts >= 3 && MessageBox.Show(
                    L10n.T("Восстановление прерванного обновления не удаётся (" + attempts + " попытки). Отменить его и открыть панель PC Control?",
                           "Відновлення перерваного оновлення не вдається (" + attempts + " спроби). Скасувати його і відкрити панель PC Control?",
                           "Recovering the interrupted update keeps failing (" + attempts + " attempts). Cancel it and open the PC Control panel?"),
                    "PC Control", MessageBoxButtons.YesNo, MessageBoxIcon.Warning) == DialogResult.Yes)
            {
                reason = "cancelled by the user after " + attempts + " attempts";
            }
            else try {
                string job = Path.GetFullPath(File.ReadAllText(pending).Trim());
                string parent = Directory.GetParent(baseDir.TrimEnd('\\')).FullName;
                if (!string.Equals(Directory.GetParent(job).FullName, parent, StringComparison.OrdinalIgnoreCase) || !Path.GetFileName(job).StartsWith(".pccontrol-update-"))
                    throw new InvalidDataException("Invalid update recovery location");
                string runner = Path.Combine(job, "runner", "python.exe");
                if (!Directory.Exists(job) || !File.Exists(runner) || !File.Exists(Path.Combine(job, "worker.py")) || !File.Exists(Path.Combine(job, "plan.json")))
                    throw new FileNotFoundException("Update workspace is missing or incomplete: " + job);
                ProcessStartInfo recovery = new ProcessStartInfo(runner, "-I \"" + Path.Combine(job, "worker.py") + "\" --job \"" + job + "\" --recover");
                recovery.UseShellExecute = false;
                recovery.CreateNoWindow = true;
                recovery.WorkingDirectory = job;
                Process recProc = Process.Start(recovery);
                recoveryStarted = true;
                try { File.WriteAllText(counterFile, (attempts + 1).ToString()); } catch { }
                ShowRecoveryNotice(recProc);
            } catch (Exception error) {
                reason = error.Message;
            }
            if (recoveryStarted) return;
            try { if (File.Exists(counterFile)) File.Delete(counterFile); } catch { }
            try {
                string invalid = pending + ".invalid";
                if (File.Exists(invalid)) File.Delete(invalid);
                File.Move(pending, invalid);
            } catch (Exception moveError) {
                MessageBox.Show(L10n.T("Не удалось восстановить обновление: ", "Не вдалося відновити оновлення: ", "Could not recover the update: ") + reason + "\n" + moveError.Message, "PC Control");
                return;
            }
        }
        // QA L2-3: a normal start — no leftovers of an old update marker
        foreach (string leftover in new[] { pending + ".invalid", pending + ".attempts" })
        {
            try { if (!File.Exists(pending) && File.Exists(leftover)) File.Delete(leftover); } catch { }
        }
        // QA L2-4: temporary setup folders of interrupted first starts (older than 1 hour)
        try
        {
            foreach (string root in new[] { Path.GetTempPath(), Path.Combine(Path.GetPathRoot(Environment.SystemDirectory), "pcc-tmp") })
            {
                if (!Directory.Exists(root)) continue;
                foreach (string pattern in new[] { "pccontrol-setup-*", "pcc-s-*" })
                foreach (string d in Directory.GetDirectories(root, pattern))
                {
                    try { if (Directory.GetLastWriteTimeUtc(d) < DateTime.UtcNow.AddHours(-1)) Directory.Delete(d, true); } catch { }
                }
            }
        }
        catch { }        string scriptPath = Path.Combine(baseDir, "scripts", "control_panel.py");

        if (!File.Exists(scriptPath))
        {
            MessageBox.Show(L10n.T("Файл 'scripts\\control_panel.py' не найден в папке программы.", "Файл 'scripts\\control_panel.py' не знайдено в теці програми.", "File 'scripts\\control_panel.py' was not found in the program folder."), "PC Control", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }

        // 1. Проверяем, запущен ли уже веб-сервер панели управления (порт 5055)
        if (IsPortOpen(CONTROL_PORT))
        {
            if (!IsOwnPanel(baseDir))
                MessageBox.Show(L10n.T("Порт панели занят другой программой или другой копией PC Control. Закройте её и повторите запуск.", "Порт панелі зайнятий іншою програмою або іншою копією PC Control. Закрийте її і запустіть знову.", "The panel port is used by another program or another copy of PC Control. Close it and start again."), "PC Control", MessageBoxButtons.OK, MessageBoxIcon.Error);
            else if (Array.IndexOf(args, "--no-browser") < 0)
                LaunchBrowser("http://127.0.0.1:" + CONTROL_PORT, showUpdate);
            return;
        }

        // 2. Ищем pythonw.exe для полностью бесшумного запуска без окна консоли
        string pythonwExe = Path.Combine(baseDir, "runtime", "pythonw.exe");
        string runtimeMarker = Path.Combine(baseDir, "runtime", "pccontrol-runtime.json");
        if ((!File.Exists(pythonwExe) || !File.Exists(runtimeMarker)) && !BootstrapRuntime(baseDir)) return;
        // Удаляем runtime только если Python ТОЧНО неисправен. Раньше медленный «холодный» старт
        // (сразу после входа в Windows, проверка антивирусом) дольше 10 с считался поломкой —
        // и вся папка runtime удалялась и скачивалась заново.
        if (CheckPython(pythonwExe) == PythonCheck.Broken)
        {
            // QA R-16: the runtime used to be deleted before the re-download; offline (or with an
            // antivirus briefly blocking python.exe) the program was then gone for good. It is set
            // aside and put back when the download fails.
            string runtimeDir = Path.Combine(baseDir, "runtime");
            string aside = runtimeDir + ".broken-" + DateTime.Now.ToString("yyyyMMddHHmmss");
            bool movedAside = false;
            try { Directory.Move(runtimeDir, aside); movedAside = true; } catch { try { Directory.Delete(runtimeDir, true); } catch { } }
            bool rebuilt = BootstrapRuntime(baseDir) && IsValidPython(pythonwExe);
            if (movedAside)
            {
                if (rebuilt) { try { Directory.Delete(aside, true); } catch { } }
                else
                {
                    try { if (Directory.Exists(runtimeDir)) Directory.Delete(runtimeDir, true); } catch { }
                    try { Directory.Move(aside, runtimeDir); } catch { }
                }
            }
            if (!rebuilt)
            {
                MessageBox.Show(L10n.T("Встроенный Python повреждён или не запускается. Распакуйте полный ZIP заново в доступную для записи папку.", "Вбудований Python пошкоджений або не запускається. Розпакуйте повний ZIP знову в теку, доступну для запису.", "The built-in Python is damaged or does not start. Extract the full ZIP again into a writable folder."), "PC Control", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }
        }

        ProcessStartInfo psi = new ProcessStartInfo();
        psi.FileName = pythonwExe;
        psi.Arguments = "-E -s \"" + scriptPath + "\"";
        if (Array.IndexOf(args, "--no-browser") >= 0) psi.Arguments += " --no-browser";
        if (showUpdate) psi.Arguments += " --check-update";
        psi.WorkingDirectory = baseDir;
        psi.UseShellExecute = false;
        psi.CreateNoWindow = true;
        psi.WindowStyle = ProcessWindowStyle.Hidden;
        psi.EnvironmentVariables.Remove("PYTHONHOME");
        psi.EnvironmentVariables.Remove("PYTHONPATH");
        psi.EnvironmentVariables["PYTHONNOUSERSITE"] = "1";

        try
        {
            using (Process child = Process.Start(psi))
            {
                // До 60 с, пока процесс панели жив: на «холодном» старте Windows ей нужно больше 15 с,
                // и раньше пользователь видел ложную ошибку, хотя панель затем открывалась.
                for (int attempt = 0; attempt < 240; attempt++)
                {
                    if (IsOwnPanel(baseDir)) return;
                    if (child == null || child.HasExited)
                    {
                        // Вторая копия панели сама выходит, если первая уже отвечает (и открывает окно).
                        if (IsOwnPanel(baseDir)) return;
                        break;
                    }
                    System.Threading.Thread.Sleep(250);
                }
                MessageBox.Show(L10n.T("Панель не подтвердила запуск. Проверьте logs в папке приложения и доступность порта ", "Панель не підтвердила запуск. Перевірте logs у теці застосунку та доступність порту ", "The panel did not confirm the start. Check logs in the application folder and that this port is free: ") + CONTROL_PORT, "PC Control", MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }
        catch (Exception ex)
        {
            MessageBox.Show(L10n.T("Ошибка при запуске панели управления:\n", "Помилка запуску панелі керування:\n", "Error starting the control panel:\n") + ex.Message, "PC Control", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }

    const int MAX_BASE_PATH = 150;

    static string PathIdentity(string path)
    {
        using (SHA256 hash = SHA256.Create())
            return BitConverter.ToString(hash.ComputeHash(Encoding.UTF8.GetBytes(path.TrimEnd('\\', '/').ToLowerInvariant()))).Replace("-", "").ToLowerInvariant();
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern IntPtr CreateFileW(string name, uint access, uint share, IntPtr sec, uint disposition, uint flags, IntPtr template);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern uint GetFinalPathNameByHandleW(IntPtr handle, StringBuilder buffer, uint size, uint flags);
    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool CloseHandle(IntPtr handle);

    /// QA П-2: the panel identifies itself by sha256(Path.resolve()) - the FINAL path with junctions,
    /// subst drives and 8.3 names resolved. GetFullPath does not resolve them, so a launch through a
    /// junction / subst drive did not recognise its own panel.
    static string RealPath(string path)
    {
        try
        {
            IntPtr h = CreateFileW(path, 0, 7 /* share read|write|delete */, IntPtr.Zero, 3 /* OPEN_EXISTING */,
                                   0x02000000 /* FILE_FLAG_BACKUP_SEMANTICS (directories) */, IntPtr.Zero);
            if (h == IntPtr.Zero || h == new IntPtr(-1)) return Path.GetFullPath(path);
            try
            {
                StringBuilder sb = new StringBuilder(1024);
                uint n = GetFinalPathNameByHandleW(h, sb, (uint)sb.Capacity, 0);
                if (n == 0 || n >= sb.Capacity) return Path.GetFullPath(path);
                string s = sb.ToString();
                if (s.StartsWith(@"\\?\UNC\")) s = @"\\" + s.Substring(8);
                else if (s.StartsWith(@"\\?\")) s = s.Substring(4);
                return s;
            }
            finally { CloseHandle(h); }
        }
        catch { return Path.GetFullPath(path); }
    }

    static bool IsOwnPanel(string baseDir)
    {
        try
        {
            string real = PathIdentity(RealPath(baseDir));
            string full = PathIdentity(Path.GetFullPath(baseDir));
            HttpWebRequest request = (HttpWebRequest)WebRequest.Create("http://127.0.0.1:" + CONTROL_PORT + "/api/identity");
            request.Proxy = null;
            request.Timeout = 500;
            request.ReadWriteTimeout = 500;
            using (WebResponse response = request.GetResponse())
            using (StreamReader reader = new StreamReader(response.GetResponseStream()))
            {
                string body = reader.ReadToEnd();
                return body.Contains("\"" + real + "\"") || body.Contains("\"" + full + "\"");
            }
        }
        catch { return false; }
    }

    static bool IsPortOpen(int port)
    {
        try
        {
            using (TcpClient client = new TcpClient())
            {
                IAsyncResult ar = client.BeginConnect("127.0.0.1", port, null, null);
                bool success = ar.AsyncWaitHandle.WaitOne(200);
                if (!success) return false;
                client.EndConnect(ar);
                return true;
            }
        }
        catch
        {
            return false;
        }
    }

    static void GetLauncherWindowLayout(out int x, out int y, out int width, out int height)
    {
        try
        {
            var wa = Screen.PrimaryScreen.WorkingArea;
            int margin = 16;
            int gap = 16;
            x = wa.X + margin;
            y = wa.Y + margin;
            if (wa.Width >= 1800)
                width = 900;
            else if (wa.Width >= 1400)
                width = Math.Min(880, (int)((wa.Width - margin * 2 - gap) * 0.49));
            else
                width = Math.Min(wa.Width - 32, Math.Max(600, (int)((wa.Width - margin * 2 - gap) * 0.5)));

            height = Math.Min(980, Math.Max(650, wa.Height - margin * 2));
        }
        catch
        {
            x = 16;
            y = 16;
            width = 900;
            height = 960;
        }
    }

    static void LaunchBrowser(string url, bool showUpdate = false)
    {
        string cacheBustUrl = url + "/?v=" + DateTime.UtcNow.Ticks + (showUpdate ? "&show_update_banner=1" : "");
        int x, y, w, h;
        GetLauncherWindowLayout(out x, out y, out w, out h);
        string windowFlags = string.Format(" --window-position={0},{1} --window-size={2},{3} ", x, y, w, h);

        string[] browserPaths = new string[]
        {
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86), @"Microsoft\Edge\Application\msedge.exe"),
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), @"Microsoft\Edge\Application\msedge.exe"),
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), @"Microsoft\Edge\Application\msedge.exe"),
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), @"Google\Chrome\Application\chrome.exe"),
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFilesX86), @"Google\Chrome\Application\chrome.exe"),
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), @"Google\Chrome\Application\chrome.exe")
        };

        foreach (string bp in browserPaths)
        {
            if (File.Exists(bp))
            {
                try
                {
                    Process.Start(bp, "--app=" + cacheBustUrl + windowFlags + "--disable-features=Translate,msEdgeTranslate,TranslateUI --disable-translate --no-first-run");
                    return;
                }
                catch {}
            }
        }

        try
        {
            Process.Start(cacheBustUrl);
        }
        catch {}
    }

    enum PythonCheck { Ok, Broken, Unknown }

    static bool IsValidPython(string path)
    {
        return CheckPython(path) != PythonCheck.Broken;
    }

    // Broken — Python точно неисправен (нет файла, не запускается как программа, неверная версия).
    // Unknown — не ответил вовремя: не повод удалять runtime, панель запустится чуть позже.
    static PythonCheck CheckPython(string path)
    {
        if (string.IsNullOrEmpty(path) || !File.Exists(path)) return PythonCheck.Broken;
        try
        {
            ProcessStartInfo psi = new ProcessStartInfo();
            psi.FileName = path;
            psi.Arguments = "-I -c \"import sys, struct; sys.exit(0 if sys.version_info >= (3, 10) and struct.calcsize('P') == 8 else 1)\"";
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.WindowStyle = ProcessWindowStyle.Hidden;

            using (Process p = Process.Start(psi))
            {
                if (p == null) return PythonCheck.Unknown;
                if (!p.WaitForExit(30000))
                {
                    try { p.Kill(); } catch {}
                    return PythonCheck.Unknown;
                }
                return p.ExitCode == 0 ? PythonCheck.Ok : PythonCheck.Broken;
            }
        }
        catch (System.ComponentModel.Win32Exception error)
        {
            // 193/216 — файл не является программой (повреждён); 2/3 — файла нет. Остальное (например,
            // временный «Отказано в доступе», пока антивирус проверяет файл) — не повод удалять runtime.
            int code = error.NativeErrorCode;
            return (code == 193 || code == 216 || code == 2 || code == 3) ? PythonCheck.Broken : PythonCheck.Unknown;
        }
        catch
        {
            return PythonCheck.Unknown;
        }
    }

}

// QA L-16: user-visible texts in the Windows UI language (uk / ru, otherwise English).
static class L10n
{
    public static string T(string ru, string uk, string en)
    {
        string l = System.Globalization.CultureInfo.CurrentUICulture.TwoLetterISOLanguageName;
        if (l == "ru") return ru;
        if (l == "uk") return uk;
        return en;
    }
}
