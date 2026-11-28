using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("PC Control Setup")]
[assembly: AssemblyProduct("PC Control")]
[assembly: AssemblyDescription("PC Control Setup and Desktop Installation Wizard")]
[assembly: AssemblyCompany("PC Control")]
[assembly: AssemblyVersion("2.5.2.0")]
[assembly: AssemblyFileVersion("2.5.2.0")]

namespace PCControl.Installer
{
    public class InstallerOptions
    {
        public bool Silent = false;
        public bool NoRun = false;
        public bool DryRun = false;
        public string TargetDir = null;
        public string SandboxDir = null;
        public bool CreateDesktopShortcut = true;
        public bool CreateStartMenuShortcut = true;
        public bool CreateStartupShortcut = false;
        public string ReportFile = null;
    }

    public static class ShellHelper
    {
        public static void CreateShortcut(string shortcutPath, string targetExe, string workingDir, string iconPath, string description)
        {
            CreateShortcut(shortcutPath, targetExe, workingDir, iconPath, description, null);
        }

        public static void CreateShortcut(string shortcutPath, string targetExe, string workingDir, string iconPath, string description, string arguments)
        {
            try
            {
                Type shellType = Type.GetTypeFromProgID("WScript.Shell");
                if (shellType == null) return;
                dynamic shell = Activator.CreateInstance(shellType);
                dynamic shortcut = shell.CreateShortcut(shortcutPath);
                shortcut.TargetPath = targetExe;
                if (!string.IsNullOrEmpty(arguments))
                {
                    shortcut.Arguments = arguments;
                }
                shortcut.WorkingDirectory = workingDir;
                if (!string.IsNullOrEmpty(iconPath) && File.Exists(iconPath))
                {
                    shortcut.IconLocation = iconPath + ",0";
                }
                shortcut.Description = description;
                shortcut.Save();
            }
            catch { }
        }

        /// The uninstaller of an installation (2.5.2: always Uninstall.exe, the legacy copy
        /// unstaller.exe is no longer shipped).
        public static string PrimaryUninstaller(string installDir)
        {
            return Path.Combine(installDir, "Uninstall.exe");
        }

        /// Installing over a copy made by 2.5.1 or older leaves its unstaller.exe behind. It is removed
        /// only after the Apps & features entry was rewritten to Uninstall.exe (RegisterUninstall).
        public static void RemoveLegacyUninstaller(string installDir)
        {
            string legacy = Path.Combine(installDir, "unstaller.exe");
            if (!File.Exists(Path.Combine(installDir, "Uninstall.exe")) || !File.Exists(legacy)) return;
            try { File.Delete(legacy); } catch { }
        }

        public static void RegisterUninstall(string installDir, string version, bool isSandbox, string sandboxDir)
        {
            if (isSandbox)
            {
                // В песочнице регистрируем в мок-файле песочницы
                string mockFile = Path.Combine(sandboxDir, "mock_windows_state.json");
                try
                {
                    string json = File.Exists(mockFile) ? File.ReadAllText(mockFile, Encoding.UTF8) : "{}";
                    string entry = string.Format("\"installed_app\": {{\"name\": \"PC Control\", \"version\": \"{0}\", \"dir\": \"{1}\"}}", version, installDir.Replace("\\", "\\\\"));
                    File.WriteAllText(Path.Combine(sandboxDir, "mock_uninstall_reg.json"), "{" + entry + "}", new UTF8Encoding(false));
                }
                catch { }
                return;
            }

            try
            {
                string subkey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\PC Control";
                using (RegistryKey k = Registry.CurrentUser.CreateSubKey(subkey))
                {
                    if (k != null)
                    {
                        k.SetValue("DisplayName", "PC Control", RegistryValueKind.String);
                        k.SetValue("DisplayVersion", version, RegistryValueKind.String);
                        k.SetValue("Publisher", "PC Control", RegistryValueKind.String);
                        k.SetValue("InstallLocation", installDir, RegistryValueKind.String);
                        // Uninstall.exe is the uninstaller (unstaller.exe was the legacy name of the same
                        // file). The values are always rewritten, so installing over an existing copy
                        // repoints its old "unstaller.exe" entry to Uninstall.exe.
                        string uninst = PrimaryUninstaller(installDir);
                        string ico = Path.Combine(installDir, "pc_control.ico");
                        k.SetValue("DisplayIcon", File.Exists(ico) ? ico : uninst, RegistryValueKind.String);
                        k.SetValue("UninstallString", "\"" + uninst + "\"", RegistryValueKind.String);
                        k.SetValue("QuietUninstallString", "\"" + uninst + "\" --silent", RegistryValueKind.String);
                        k.SetValue("URLInfoAbout", "https://github.com/lavi-666/pc-control", RegistryValueKind.String);
                        k.SetValue("NoModify", 1, RegistryValueKind.DWord);
                        k.SetValue("NoRepair", 1, RegistryValueKind.DWord);
                    }
                }
            }
            catch { }
        }
    }

    public static class SetupEngine
    {
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool AttachConsole(int dwProcessId);

        public static void EnsureConsoleOutput()
        {
            try
            {
                AttachConsole(-1);
                var stdOut = Console.OpenStandardOutput();
                if (stdOut != null && stdOut != Stream.Null)
                    Console.SetOut(new StreamWriter(stdOut, new UTF8Encoding(false)) { AutoFlush = true });
            }
            catch { }
        }

        public const int MaxInstallPathLength = 150;

        public static bool ValidateInstallDirectory(string rawPath, out string validationError, out string normalizedPath)
        {
            validationError = null;
            normalizedPath = null;

            if (string.IsNullOrWhiteSpace(rawPath))
            {
                validationError = L10n.T("Путь к папке установки не может быть пустым.", "Шлях до теки встановлення не може бути порожнім.", "The install folder path cannot be empty.");
                return false;
            }

            try
            {
                normalizedPath = Path.GetFullPath(rawPath.Trim().Trim('"', '\''));
            }
            catch (Exception ex)
            {
                validationError = L10n.T("Недопустимый формат пути: ", "Неприпустимий формат шляху: ", "Invalid path format: ") + ex.Message;
                return false;
            }

            // QA П-3: the deepest file of the private Python runtime is ~110 characters below the
            // program folder: longer folder paths break loading of native modules (and MAX_PATH).
            if (normalizedPath.TrimEnd('\\', '/').Length > MaxInstallPathLength)
            {
                int pathLen = normalizedPath.TrimEnd('\\', '/').Length;
                string shortPath = Path.Combine(Path.GetPathRoot(normalizedPath) ?? "C:\\", "PC Control");
                validationError = string.Format(L10n.T(
                    "Путь к папке установки слишком длинный ({0} символов, допустимо до {1}). Выберите папку ближе к корню диска, например {2}.",
                    "Шлях до теки встановлення задовгий ({0} символів, дозволено до {1}). Виберіть теку ближче до кореня диска, наприклад {2}.",
                    "The install path is too long ({0} characters, up to {1} allowed). Choose a folder closer to the drive root, for example {2}."),
                    pathLen, MaxInstallPathLength, shortPath);
                return false;
            }

            // Запрет установки непосредственно в корень любого диска (C:\, D:\, etc.)
            string root = Path.GetPathRoot(normalizedPath);
            if (!string.IsNullOrEmpty(root))
            {
                string normTrim = normalizedPath.TrimEnd('\\', '/');
                string rootTrim = root.TrimEnd('\\', '/');
                if (string.Equals(normTrim, rootTrim, StringComparison.OrdinalIgnoreCase) ||
                    Regex.IsMatch(normalizedPath, @"^[a-zA-Z]:\\?$"))
                {
                    validationError = string.Format(L10n.T("Установка непосредственно в корень диска ({0}) запрещена в целях безопасности системы. Выберите отдельную подпапку (например, {1}).", "Встановлення безпосередньо в корінь диска ({0}) заборонено з міркувань безпеки системи. Виберіть окрему підтеку (наприклад, {1}).", "Installing directly into the drive root ({0}) is not allowed. Choose a subfolder (for example, {1})."), root, Path.Combine(root, "PC Control"));
                    return false;
                }
            }

            // Запрет установки в системные каталоги Windows
            string winDir = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
            if (!string.IsNullOrEmpty(winDir) && normalizedPath.StartsWith(winDir, StringComparison.OrdinalIgnoreCase))
            {
                validationError = string.Format(L10n.T("Установка в системную директорию Windows ({0}) строго запрещена.", "Встановлення в системну теку Windows ({0}) заборонено.", "Installing into the Windows system folder ({0}) is not allowed."), winDir);
                return false;
            }

            string sysDir = Environment.GetFolderPath(Environment.SpecialFolder.System);
            if (!string.IsNullOrEmpty(sysDir) && normalizedPath.StartsWith(sysDir, StringComparison.OrdinalIgnoreCase))
            {
                validationError = L10n.T("Установка в системную директорию System32 строго запрещена.", "Встановлення в системну теку System32 заборонено.", "Installing into System32 is not allowed.");
                return false;
            }

            // Защита от установки прямо в корни системных папок пользователя
            var genericFolders = new Environment.SpecialFolder[]
            {
                Environment.SpecialFolder.ProgramFiles,
                Environment.SpecialFolder.ProgramFilesX86,
                Environment.SpecialFolder.UserProfile,
                Environment.SpecialFolder.Desktop,
                Environment.SpecialFolder.DesktopDirectory,
                Environment.SpecialFolder.MyDocuments,
                Environment.SpecialFolder.ApplicationData,
                Environment.SpecialFolder.LocalApplicationData
            };

            foreach (var sf in genericFolders)
            {
                try
                {
                    string specPath = Environment.GetFolderPath(sf);
                    if (!string.IsNullOrEmpty(specPath) && string.Equals(normalizedPath.TrimEnd('\\', '/'), specPath.TrimEnd('\\', '/'), StringComparison.OrdinalIgnoreCase))
                    {
                        normalizedPath = Path.Combine(specPath, "PC Control");
                        break;
                    }
                }
                catch { }
            }

            // Проверка на посторонние файлы в уже существующей директории
            if (Directory.Exists(normalizedPath))
            {
                try
                {
                    var existingFiles = Directory.GetFiles(normalizedPath);
                    if (existingFiles.Length > 0)
                    {
                        bool isPcControl = File.Exists(Path.Combine(normalizedPath, "install_manifest.json")) ||
                                           File.Exists(Path.Combine(normalizedPath, "Launcher.exe")) ||
                                           File.Exists(Path.Combine(normalizedPath, "pc_control.ico"));
                        if (!isPcControl)
                        {
                            // Директория содержит посторонние файлы — изолируем в подпапку PC Control
                            normalizedPath = Path.Combine(normalizedPath, "PC Control");
                        }
                    }
                }
                catch { }
            }

            return true;
        }

        public class ManifestFileInfo
        {
            public string RelPath;
            public long Size;
            public string Sha256;
        }

        public static string ComputeFileSha256(string filePath)
        {
            using (var sha = SHA256.Create())
            using (var fs = File.OpenRead(filePath))
            {
                byte[] hash = sha.ComputeHash(fs);
                var sb = new StringBuilder(hash.Length * 2);
                foreach (byte b in hash) sb.Append(b.ToString("x2"));
                return sb.ToString();
            }
        }

        public static string GetDefaultInstallDir()
        {
            string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            if (string.IsNullOrEmpty(localApp)) localApp = @"C:\PCControl";
            return Path.Combine(localApp, @"Programs\PC Control");
        }

        public static Stream GetPayloadStream()
        {
            var asm = Assembly.GetExecutingAssembly();
            foreach (string name in asm.GetManifestResourceNames())
            {
                if (name.EndsWith("payload.zip", StringComparison.OrdinalIgnoreCase) ||
                    name.IndexOf("payload", StringComparison.OrdinalIgnoreCase) >= 0)
                {
                    return asm.GetManifestResourceStream(name);
                }
            }

            // Fallback для разработки: проверяем рядом лежащие архивы
            string baseDir = AppDomain.CurrentDomain.BaseDirectory;
            string[] candidates = new string[]
            {
                Path.Combine(baseDir, "payload.zip"),
                Path.Combine(baseDir, "dist", "PC_Control_Windows.zip"),
                Path.Combine(baseDir, "PC_Control_Windows.zip")
            };
            foreach (string c in candidates)
            {
                if (File.Exists(c)) return new FileStream(c, FileMode.Open, FileAccess.Read, FileShare.Read);
            }
            return null;
        }

        private static string EscapeJsonString(string value)
        {
            if (value == null) return "";
            var sb = new StringBuilder(value.Length + 8);
            foreach (char c in value)
            {
                if (c == '"') sb.Append("\\\"");
                else if (c == '\\') sb.Append("\\\\");
                else if (c == '\b') sb.Append("\\b");
                else if (c == '\f') sb.Append("\\f");
                else if (c == '\n') sb.Append("\\n");
                else if (c == '\r') sb.Append("\\r");
                else if (c == '\t') sb.Append("\\t");
                else if (c < 32) sb.AppendFormat("\\u{0:x4}", (int)c);
                else sb.Append(c);
            }
            return sb.ToString();
        }

        public static bool ExtractPayload(Stream zipStream, string targetDir, Action<string, int> progressCallback, out string error)
        {
            error = null;
            if (zipStream == null)
            {
                error = L10n.T("Встроенный архив приложения не найден.", "Вбудований архів застосунку не знайдено.", "The embedded application archive was not found.");
                return false;
            }

            try
            {
                Directory.CreateDirectory(targetDir);
                string canonicalRoot = Path.GetFullPath(targetDir).TrimEnd('\\', '/') + "\\";
                const long MaxTotalExtractedBytes = 512L * 1024L * 1024L;
                long totalExtractedBytes = 0;
                var installedFiles = new List<ManifestFileInfo>();

                using (var archive = new ZipArchive(zipStream, ZipArchiveMode.Read))
                {
                    int total = archive.Entries.Count;
                    int count = 0;

                    foreach (var entry in archive.Entries)
                    {
                        count++;
                        int pct = Math.Min(90, (int)((count * 100.0) / Math.Max(1, total)));

                        // Убираем префикс корневой папки, если архив упакован как PC_Control/...
                        string relName = entry.FullName;
                        if (relName.StartsWith("PC_Control/", StringComparison.OrdinalIgnoreCase))
                            relName = relName.Substring("PC_Control/".Length);
                        else if (relName.StartsWith("PC_Control\\", StringComparison.OrdinalIgnoreCase))
                            relName = relName.Substring("PC_Control\\".Length);

                        if (string.IsNullOrWhiteSpace(relName)) continue;

                        string normalizedRel = relName.Replace('/', '\\');
                        if (Path.IsPathRooted(relName) || Path.IsPathRooted(normalizedRel))
                        {
                            throw new InvalidDataException("Unsafe rooted archive entry: " + entry.FullName);
                        }

                        string destPath = Path.GetFullPath(Path.Combine(targetDir, normalizedRel));

                        if (entry.FullName.EndsWith("/") || entry.FullName.EndsWith("\\"))
                        {
                            string destDirNorm = destPath.TrimEnd('\\', '/') + "\\";
                            if (!destDirNorm.StartsWith(canonicalRoot, StringComparison.OrdinalIgnoreCase))
                            {
                                throw new InvalidDataException("Archive directory entry escapes target directory: " + entry.FullName);
                            }
                            Directory.CreateDirectory(destPath);
                            continue;
                        }

                        if (!destPath.StartsWith(canonicalRoot, StringComparison.OrdinalIgnoreCase))
                        {
                            throw new InvalidDataException("Archive entry escapes target directory: " + entry.FullName);
                        }

                        Directory.CreateDirectory(Path.GetDirectoryName(destPath));
                        progressCallback(L10n.T("Распаковка: ", "Розпакування: ", "Extracting: ") + relName, pct);

                        // Извлечение и вычисление SHA-256 в один потоковый проход
                        long fileLen = 0;
                        string shaHex;
                        using (var entryStream = entry.Open())
                        using (var outFs = new FileStream(destPath, FileMode.Create, FileAccess.Write, FileShare.None))
                        using (var sha = SHA256.Create())
                        {
                            byte[] buffer = new byte[64 * 1024];
                            int read;
                            while ((read = entryStream.Read(buffer, 0, buffer.Length)) > 0)
                            {
                                totalExtractedBytes += read;
                                if (totalExtractedBytes > MaxTotalExtractedBytes)
                                {
                                    throw new InvalidDataException("Archive exceeds maximum allowed extracted size (512 MB).");
                                }
                                outFs.Write(buffer, 0, read);
                                sha.TransformBlock(buffer, 0, read, null, 0);
                                fileLen += read;
                            }
                            sha.TransformFinalBlock(new byte[0], 0, 0);
                            byte[] hashBytes = sha.Hash;
                            var sbHash = new StringBuilder(hashBytes.Length * 2);
                            foreach (byte b in hashBytes) sbHash.Append(b.ToString("x2"));
                            shaHex = sbHash.ToString();
                        }

                        installedFiles.Add(new ManifestFileInfo
                        {
                            RelPath = normalizedRel,
                            Size = fileLen,
                            Sha256 = shaHex
                        });
                    }
                }

                // Запись манифеста установки install_manifest.json
                progressCallback(L10n.T("Формирование манифеста целостности установки...", "Створення маніфесту цілісності встановлення...", "Writing the installation integrity manifest..."), 92);
                string manifestPath = Path.Combine(targetDir, "install_manifest.json");
                var sb = new StringBuilder();
                sb.AppendLine("{");
                sb.AppendLine("  \"schema_version\": 1,");
                sb.AppendLine("  \"application\": \"PC Control\",");
                sb.AppendLine("  \"version\": \"2.5.2\",");
                sb.AppendLine(string.Format("  \"installed_at\": \"{0:o}\",", DateTime.UtcNow));
                sb.AppendLine(string.Format("  \"install_dir\": \"{0}\",", EscapeJsonString(targetDir)));
                sb.AppendLine("  \"files\": [");
                for (int i = 0; i < installedFiles.Count; i++)
                {
                    var f = installedFiles[i];
                    sb.Append(string.Format("    {{\"path\": \"{0}\", \"size\": {1}, \"sha256\": \"{2}\"}}",
                        EscapeJsonString(f.RelPath), f.Size, EscapeJsonString(f.Sha256)));
                    if (i < installedFiles.Count - 1) sb.Append(",");
                    sb.AppendLine();
                }
                sb.AppendLine("  ]");
                sb.AppendLine("}");
                File.WriteAllText(manifestPath, sb.ToString(), new UTF8Encoding(false));

                return true;
            }
            catch (Exception ex)
            {
                error = ex.Message;
                return false;
            }
        }
    }

    public class SetupWizardForm : Form
    {
        private InstallerOptions _opts;
        private TextBox _txtTargetDir;
        private Button _btnBrowse;
        private CheckBox _chkDesktop;
        private CheckBox _chkStartMenu;
        private CheckBox _chkStartup;
        private CheckBox _chkLaunchNow;
        private StyledProgressBar _progressBar;
        private Label _lblStatus;
        private Label _lblProgressTitle;
        private Label _lblPercent;
        private Label _lblInstallSummary;
        private Button _btnInstall;
        private Button _btnCancel;
        private Panel _pnlStep1;
        private Panel _pnlStep2;
        private bool _installFinished = false;

        // PC Control Unified Theme Tokens
        private static readonly Color ColBg = Color.FromArgb(10, 11, 13);
        private static readonly Color ColCard = Color.FromArgb(19, 21, 25);
        private static readonly Color ColCardBorder = Color.FromArgb(38, 42, 50);
        private static readonly Color ColSurface2 = Color.FromArgb(28, 31, 37);
        private static readonly Color ColSurface3 = Color.FromArgb(37, 41, 49);
        private static readonly Color ColBorderStrong = Color.FromArgb(54, 60, 72);
        private static readonly Color ColText = Color.FromArgb(244, 245, 247);
        private static readonly Color ColSubtext = Color.FromArgb(158, 164, 176);
        private static readonly Color ColMuted = Color.FromArgb(113, 119, 132);
        private static readonly Color ColBrandRed = Color.FromArgb(255, 0, 51);
        private static readonly Color ColOkGreen = Color.FromArgb(34, 197, 94);

        [DllImport("dwmapi.dll")]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int attrValue, int attrSize);

        public SetupWizardForm(InstallerOptions opts)
        {
            _opts = opts;
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw | ControlStyles.UserPaint, true);
            DoubleBuffered = true;
            InitializeComponents();
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            try
            {
                int dark = 1;
                if (DwmSetWindowAttribute(Handle, 20, ref dark, sizeof(int)) != 0)
                    DwmSetWindowAttribute(Handle, 19, ref dark, sizeof(int));
            }
            catch { }
        }

        internal static GraphicsPath RoundedRect(RectangleF r, float radius)
        {
            var path = new GraphicsPath();
            float d = radius * 2f;
            if (radius <= 0f || r.Width <= d || r.Height <= d)
            {
                path.AddRectangle(r);
                return path;
            }
            path.AddArc(r.X, r.Y, d, d, 180f, 90f);
            path.AddArc(r.Right - d, r.Y, d, d, 270f, 90f);
            path.AddArc(r.Right - d, r.Bottom - d, d, d, 0f, 90f);
            path.AddArc(r.X, r.Bottom - d, d, d, 90f, 90f);
            path.CloseFigure();
            return path;
        }

        internal static void DrawBrandBadge(Graphics g, int x, int y, int size)
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.PixelOffsetMode = PixelOffsetMode.HighQuality;

            // Subtle outer red ambient glow
            for (int i = 3; i >= 1; i--)
            {
                var glowRect = new RectangleF(x - i * 2f, y - i * 2f, size + i * 4f, size + i * 4f);
                using (var gp = RoundedRect(glowRect, 11f + i))
                using (var br = new SolidBrush(Color.FromArgb(14 - i * 3, 255, 0, 51)))
                {
                    g.FillPath(br, gp);
                }
            }

            var boxRect = new RectangleF(x, y, size, size);
            using (var gp = RoundedRect(boxRect, 11f))
            {
                using (var br = new SolidBrush(Color.FromArgb(5, 5, 7)))
                    g.FillPath(br, gp);
                using (var pen = new Pen(Color.FromArgb(180, 255, 0, 51), 1.4f))
                    g.DrawPath(pen, gp);
            }

            using (var f = new Font("Segoe UI", 13.5f, FontStyle.Bold))
            {
                TextRenderer.DrawText(g, "PC", f, new Rectangle(x, y - 1, size, size), ColBrandRed,
                    TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPadding);
            }
        }

        protected override void OnPaintBackground(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.Clear(ColBg);
            g.SmoothingMode = SmoothingMode.AntiAlias;

            // Top ambient crimson glow matching PcViews.BodyBackground
            using (var path = new GraphicsPath())
            {
                var glowBounds = new Rectangle(ClientSize.Width / 2 - 280, -140, 560, 260);
                path.AddEllipse(glowBounds);
                using (var pgb = new PathGradientBrush(path))
                {
                    pgb.CenterColor = Color.FromArgb(26, 255, 0, 51);
                    pgb.SurroundColors = new Color[] { Color.FromArgb(0, 10, 11, 13) };
                    g.FillPath(pgb, path);
                }
            }

            // Bottom footer separator line
            using (var pen = new Pen(Color.FromArgb(28, 31, 38), 1f))
            {
                g.DrawLine(pen, 26, ClientSize.Height - 66, ClientSize.Width - 26, ClientSize.Height - 66);
            }
        }

        private sealed class HeaderBannerPanel : Panel
        {
            public string TitleText;
            public string SubtitleText;
            public string PillText;

            public HeaderBannerPanel()
            {
                SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw | ControlStyles.UserPaint, true);
                DoubleBuffered = true;
            }

            protected override void OnPaint(PaintEventArgs e)
            {
                var g = e.Graphics;
                g.SmoothingMode = SmoothingMode.AntiAlias;
                g.TextRenderingHint = System.Drawing.Text.TextRenderingHint.ClearTypeGridFit;

                using (var br = new LinearGradientBrush(ClientRectangle, Color.FromArgb(20, 22, 27), Color.FromArgb(14, 15, 19), LinearGradientMode.Vertical))
                {
                    g.FillRectangle(br, ClientRectangle);
                }

                // Soft crimson top-left radial glow
                using (var gpGlow = new GraphicsPath())
                {
                    gpGlow.AddEllipse(new Rectangle(-40, -50, 260, 180));
                    using (var pgb = new PathGradientBrush(gpGlow))
                    {
                        pgb.CenterColor = Color.FromArgb(30, 255, 0, 51);
                        pgb.SurroundColors = new Color[] { Color.FromArgb(0, 14, 15, 19) };
                        g.FillPath(pgb, gpGlow);
                    }
                }

                DrawBrandBadge(g, 26, 19, 44);

                using (var fTitle = new Font("Segoe UI", 13.5f, FontStyle.Bold))
                {
                    TextRenderer.DrawText(g, TitleText ?? "", fTitle, new Point(82, 15), ColText, TextFormatFlags.NoPrefix);
                }

                using (var fSub = new Font("Segoe UI", 9f, FontStyle.Regular))
                {
                    TextRenderer.DrawText(g, SubtitleText ?? "", fSub, new Rectangle(83, 44, Width - 110, 32), ColSubtext,
                        TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
                }

                // Status Pill on top right (aligned with title row)
                if (!string.IsNullOrEmpty(PillText))
                {
                    using (var fPill = new Font("Segoe UI", 8.5f, FontStyle.Bold))
                    {
                        Size ts = TextRenderer.MeasureText(g, PillText, fPill, new Size(200, 24), TextFormatFlags.NoPadding);
                        int pw = ts.Width + 32;
                        int ph = 26;
                        int px = Width - 26 - pw;
                        int py = 15;
                        var pillRect = new RectangleF(px, py, pw, ph);
                        using (var gp = RoundedRect(pillRect, 13f))
                        {
                            using (var br = new SolidBrush(ColSurface2))
                                g.FillPath(br, gp);
                            using (var pen = new Pen(ColCardBorder, 1f))
                                g.DrawPath(pen, gp);
                        }
                        using (var dotBr = new SolidBrush(ColOkGreen))
                        {
                            g.FillEllipse(dotBr, px + 11f, py + 9.5f, 7f, 7f);
                        }
                        TextRenderer.DrawText(g, PillText, fPill, new Rectangle(px + 22, py, pw - 26, ph), ColSubtext,
                            TextFormatFlags.VerticalCenter | TextFormatFlags.Left | TextFormatFlags.NoPadding);
                    }
                }

                // Bottom border line with subtle crimson highlight near the logo
                using (var pen = new Pen(ColCardBorder, 1f))
                {
                    g.DrawLine(pen, 0, Height - 1, Width, Height - 1);
                }
                using (var lg = new LinearGradientBrush(new Point(26, Height - 1), new Point(220, Height - 1), Color.FromArgb(140, 255, 0, 51), Color.FromArgb(0, 255, 0, 51)))
                using (var pen = new Pen(lg, 1f))
                {
                    g.DrawLine(pen, 26, Height - 1, 220, Height - 1);
                }
            }
        }

        private sealed class CardPanel : Panel
        {
            public string SectionTitle;

            public CardPanel()
            {
                SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw | ControlStyles.UserPaint, true);
                DoubleBuffered = true;
                BackColor = ColCard;
            }

            protected override void OnPaintBackground(PaintEventArgs e) { }

            protected override void OnPaint(PaintEventArgs e)
            {
                var g = e.Graphics;
                Color parentBg = (Parent is CardPanel) ? ColCard : ColBg;
                g.Clear(parentBg);
                g.SmoothingMode = SmoothingMode.AntiAlias;
                g.PixelOffsetMode = PixelOffsetMode.HighQuality;
                g.TextRenderingHint = System.Drawing.Text.TextRenderingHint.ClearTypeGridFit;

                var rect = new RectangleF(1f, 1f, Width - 2f, Height - 2f);
                using (var gp = RoundedRect(rect, 14f))
                {
                    using (var br = new SolidBrush(ColCard))
                        g.FillPath(br, gp);
                    using (var pen = new Pen(ColCardBorder, 1f))
                        g.DrawPath(pen, gp);
                }

                if (!string.IsNullOrEmpty(SectionTitle))
                {
                    using (var f = new Font("Segoe UI", 8.25f, FontStyle.Bold))
                    {
                        TextRenderer.DrawText(g, SectionTitle.ToUpperInvariant(), f, new Point(18, 13), ColMuted, TextFormatFlags.NoPrefix);
                    }
                }
            }
        }

        private sealed class InputFramePanel : Panel
        {
            public TextBox InnerTextBox;

            public InputFramePanel()
            {
                SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw | ControlStyles.UserPaint, true);
                DoubleBuffered = true;
                BackColor = ColCard;
            }

            protected override void OnPaintBackground(PaintEventArgs e) { }

            protected override void OnPaint(PaintEventArgs e)
            {
                var g = e.Graphics;
                g.Clear(ColCard);
                g.SmoothingMode = SmoothingMode.AntiAlias;
                g.PixelOffsetMode = PixelOffsetMode.HighQuality;

                bool focused = InnerTextBox != null && InnerTextBox.Focused;
                var rect = new RectangleF(1f, 1f, Width - 2f, Height - 2f);
                using (var gp = RoundedRect(rect, 10f))
                {
                    using (var br = new SolidBrush(ColSurface2))
                        g.FillPath(br, gp);
                    using (var pen = new Pen(focused ? Color.FromArgb(210, 255, 0, 51) : ColBorderStrong, focused ? 1.4f : 1f))
                        g.DrawPath(pen, gp);
                }
            }
        }

        private sealed class StyledCheckBox : CheckBox
        {
            public bool IsAccentRow = false;
            private bool _hovered = false;

            public StyledCheckBox()
            {
                SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw | ControlStyles.UserPaint, true);
                DoubleBuffered = true;
                AutoSize = false;
                Cursor = Cursors.Hand;
                BackColor = ColCard;
            }

            protected override void OnPaintBackground(PaintEventArgs pevent) { }
            protected override void OnMouseEnter(EventArgs e) { _hovered = true; Invalidate(); base.OnMouseEnter(e); }
            protected override void OnMouseLeave(EventArgs e) { _hovered = false; Invalidate(); base.OnMouseLeave(e); }
            protected override void OnCheckedChanged(EventArgs e) { Invalidate(); base.OnCheckedChanged(e); }

            protected override void OnPaint(PaintEventArgs e)
            {
                var g = e.Graphics;
                Color parentBg = (Parent is CardPanel) ? ColCard : ColBg;
                g.Clear(parentBg);
                g.SmoothingMode = SmoothingMode.AntiAlias;
                g.PixelOffsetMode = PixelOffsetMode.HighQuality;
                g.TextRenderingHint = System.Drawing.Text.TextRenderingHint.ClearTypeGridFit;

                var rowRect = new RectangleF(1f, 1f, Width - 2f, Height - 2f);
                Color rowBg, rowBorder;
                if (IsAccentRow && Checked)
                {
                    rowBg = _hovered ? Color.FromArgb(40, 18, 25) : Color.FromArgb(31, 14, 20);
                    rowBorder = Color.FromArgb(115, 255, 0, 51);
                }
                else
                {
                    rowBg = _hovered ? ColSurface3 : ColSurface2;
                    rowBorder = _hovered ? ColBorderStrong : Color.FromArgb(42, 47, 56);
                }

                using (var gp = RoundedRect(rowRect, 9f))
                {
                    using (var br = new SolidBrush(rowBg))
                        g.FillPath(br, gp);
                    using (var pen = new Pen(rowBorder, 1f))
                        g.DrawPath(pen, gp);
                }

                float boxSize = 18f;
                float boxX = 12f;
                float boxY = (Height - boxSize) / 2f;
                var boxRect = new RectangleF(boxX, boxY, boxSize, boxSize);
                using (var gpBox = RoundedRect(boxRect, 5f))
                {
                    if (Checked)
                    {
                        using (var br = new SolidBrush(ColBrandRed))
                            g.FillPath(br, gpBox);
                        using (var pen = new Pen(Color.White, 2f))
                        {
                            pen.StartCap = LineCap.Round;
                            pen.EndCap = LineCap.Round;
                            pen.LineJoin = LineJoin.Round;
                            g.DrawLines(pen, new PointF[]
                            {
                                new PointF(boxX + 4.5f, boxY + 9.2f),
                                new PointF(boxX + 7.8f, boxY + 12.6f),
                                new PointF(boxX + 13.6f, boxY + 5.8f)
                            });
                        }
                    }
                    else
                    {
                        using (var br = new SolidBrush(Color.FromArgb(17, 19, 23)))
                            g.FillPath(br, gpBox);
                        using (var pen = new Pen(_hovered ? Color.FromArgb(115, 125, 142) : Color.FromArgb(72, 79, 92), 1.4f))
                            g.DrawPath(pen, gpBox);
                    }
                }

                Color textCol = !Enabled ? ColMuted : (Checked ? ColText : Color.FromArgb(208, 213, 222));
                var textRect = new Rectangle(41, 0, Width - 50, Height);
                TextRenderer.DrawText(g, Text, Font, textRect, textCol,
                    TextFormatFlags.VerticalCenter | TextFormatFlags.Left | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
            }
        }

        private sealed class StyledProgressBar : Control
        {
            public int Minimum = 0;
            public int Maximum = 100;
            public ProgressBarStyle Style = ProgressBarStyle.Continuous;
            private int _value = 0;

            public int Value
            {
                get { return _value; }
                set
                {
                    int v = Math.Min(Maximum, Math.Max(Minimum, value));
                    if (_value != v)
                    {
                        _value = v;
                        Invalidate();
                    }
                }
            }

            public StyledProgressBar()
            {
                SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw | ControlStyles.UserPaint, true);
                DoubleBuffered = true;
                TabStop = false;
                BackColor = ColCard;
            }

            protected override void OnPaintBackground(PaintEventArgs pevent) { }

            protected override void OnPaint(PaintEventArgs e)
            {
                var g = e.Graphics;
                Color parentBg = (Parent is CardPanel) ? ColCard : ColBg;
                g.Clear(parentBg);
                g.SmoothingMode = SmoothingMode.AntiAlias;
                g.PixelOffsetMode = PixelOffsetMode.HighQuality;

                var trackRect = new RectangleF(1f, 1f, Width - 2f, Height - 2f);
                float radius = (Height - 2f) / 2f;
                using (var gpTrack = RoundedRect(trackRect, radius))
                {
                    using (var br = new SolidBrush(ColSurface2))
                        g.FillPath(br, gpTrack);
                    using (var pen = new Pen(ColCardBorder, 1f))
                        g.DrawPath(pen, gpTrack);
                }

                int range = Math.Max(1, Maximum - Minimum);
                double ratio = Math.Min(1.0, Math.Max(0.0, (double)(_value - Minimum) / range));
                float fillW = (float)((Width - 2.0) * ratio);
                if (fillW > 4f)
                {
                    var fillRect = new RectangleF(1f, 1f, fillW, Height - 2f);
                    using (var gpFill = RoundedRect(fillRect, radius))
                    {
                        Color c1 = _value >= 100 ? Color.FromArgb(22, 163, 74) : Color.FromArgb(230, 0, 46);
                        Color c2 = _value >= 100 ? ColOkGreen : Color.FromArgb(255, 51, 92);
                        using (var br = new LinearGradientBrush(fillRect, c1, c2, LinearGradientMode.Horizontal))
                        {
                            g.FillPath(br, gpFill);
                        }
                    }
                }
            }
        }

        private sealed class StyledButton : Button
        {
            public bool IsPrimary = false;
            private bool _hovered = false;
            private bool _pressed = false;

            public StyledButton()
            {
                SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw | ControlStyles.UserPaint, true);
                DoubleBuffered = true;
                FlatStyle = FlatStyle.Flat;
                FlatAppearance.BorderSize = 0;
                Cursor = Cursors.Hand;
            }

            protected override void OnPaintBackground(PaintEventArgs pevent) { }
            protected override void OnMouseEnter(EventArgs e) { _hovered = true; Invalidate(); base.OnMouseEnter(e); }
            protected override void OnMouseLeave(EventArgs e) { _hovered = false; _pressed = false; Invalidate(); base.OnMouseLeave(e); }
            protected override void OnMouseDown(MouseEventArgs mevent) { if (mevent.Button == MouseButtons.Left) { _pressed = true; Invalidate(); } base.OnMouseDown(mevent); }
            protected override void OnMouseUp(MouseEventArgs mevent) { _pressed = false; Invalidate(); base.OnMouseUp(mevent); }

            protected override void OnPaint(PaintEventArgs e)
            {
                var g = e.Graphics;
                Color parentBg = (Parent is CardPanel) ? ColCard : ColBg;
                g.Clear(parentBg);
                g.SmoothingMode = SmoothingMode.AntiAlias;
                g.PixelOffsetMode = PixelOffsetMode.HighQuality;
                g.TextRenderingHint = System.Drawing.Text.TextRenderingHint.ClearTypeGridFit;

                var rect = new RectangleF(1f, 1f, Width - 2f, Height - 2f);
                Color bg = BackColor;
                Color borderCol = Color.Transparent;
                Color fg = ForeColor;

                if (!Enabled)
                {
                    bg = Color.FromArgb(22, 24, 29);
                    borderCol = Color.FromArgb(35, 38, 46);
                    fg = Color.FromArgb(90, 96, 110);
                }
                else
                {
                    bool isCustomColor = (bg.R > 180 || bg.G > 140);
                    if (IsPrimary || isCustomColor)
                    {
                        if (_pressed)
                            bg = Color.FromArgb(Math.Max(0, bg.R - 35), Math.Max(0, bg.G - 25), Math.Max(0, bg.B - 25));
                        else if (_hovered)
                            bg = Color.FromArgb(Math.Min(255, bg.R + 15), Math.Min(255, bg.G + 20), Math.Min(255, bg.B + 20));
                    }
                    else
                    {
                        bg = _pressed ? Color.FromArgb(22, 25, 30) : (_hovered ? ColSurface3 : ColSurface2);
                        borderCol = _hovered ? ColBorderStrong : Color.FromArgb(52, 58, 69);
                    }
                }

                using (var gp = RoundedRect(rect, 10f))
                {
                    using (var br = new SolidBrush(bg))
                        g.FillPath(br, gp);
                    if (borderCol != Color.Transparent)
                    {
                        using (var pen = new Pen(borderCol, 1f))
                            g.DrawPath(pen, gp);
                    }
                }

                TextRenderer.DrawText(g, Text, Font, new Rectangle(0, 0, Width, Height), fg,
                    TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
            }
        }

        private void InitializeComponents()
        {
            Text = L10n.T("Установка PC Control", "Встановлення PC Control", "PC Control Setup");
            ClientSize = new Size(660, 504);
            StartPosition = FormStartPosition.CenterScreen;
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;
            BackColor = ColBg;
            ForeColor = ColText;
            Font = new Font("Segoe UI", 9.5f, FontStyle.Regular);

            try
            {
                Icon appIcon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
                if (appIcon != null) Icon = appIcon;
            }
            catch { }

            // Header Banner (App Style)
            var pnlHeader = new HeaderBannerPanel
            {
                Dock = DockStyle.Top,
                Height = 82,
                TitleText = L10n.T("PC Control — Мастер установки", "PC Control — Майстер встановлення", "PC Control — Setup Wizard"),
                SubtitleText = L10n.T("Установка центра удалённого управления компьютером для Windows и Android", "Встановлення центру віддаленого керування комп’ютером для Windows і Android", "Remote PC control center for Windows and Android"),
                PillText = "PC Control · v2.5.2"
            };
            Controls.Add(pnlHeader);

            // Container Panel 1: Settings (Step 1)
            _pnlStep1 = new Panel
            {
                Location = new Point(26, 96),
                Size = new Size(608, 330),
                BackColor = Color.Transparent
            };

            // Card 1: Installation Directory
            var cardDir = new CardPanel
            {
                Location = new Point(0, 0),
                Size = new Size(608, 110),
                SectionTitle = L10n.T("Папка установки", "Тека встановлення", "Install Location")
            };

            var lblDir = new Label
            {
                Text = L10n.T("Папка установки (рекомендуется для текущего пользователя без прав админа):", "Тека встановлення (рекомендовано для поточного користувача без прав адміністратора):", "Install folder (recommended: for the current user, no admin rights):"),
                Location = new Point(18, 34),
                Size = new Size(572, 18),
                Font = new Font("Segoe UI", 8.75f, FontStyle.Regular),
                ForeColor = ColSubtext,
                BackColor = Color.Transparent
            };
            cardDir.Controls.Add(lblDir);

            var inputFrame = new InputFramePanel
            {
                Location = new Point(18, 57),
                Size = new Size(464, 36)
            };

            _txtTargetDir = new TextBox
            {
                Location = new Point(12, 8),
                Size = new Size(440, 20),
                BorderStyle = BorderStyle.None,
                BackColor = ColSurface2,
                ForeColor = ColText,
                Font = new Font("Segoe UI", 9.5f, FontStyle.Regular),
                Text = _opts.TargetDir ?? SetupEngine.GetDefaultInstallDir()
            };
            inputFrame.InnerTextBox = _txtTargetDir;
            _txtTargetDir.GotFocus += (s, e) => inputFrame.Invalidate();
            _txtTargetDir.LostFocus += (s, e) => inputFrame.Invalidate();
            inputFrame.Controls.Add(_txtTargetDir);
            cardDir.Controls.Add(inputFrame);

            _btnBrowse = new StyledButton
            {
                Text = L10n.T("Обзор...", "Огляд...", "Browse..."),
                Location = new Point(490, 57),
                Size = new Size(100, 36),
                BackColor = ColSurface2,
                ForeColor = ColText,
                Font = new Font("Segoe UI", 9f, FontStyle.Bold)
            };
            _btnBrowse.Click += (s, e) => {
                using (var fbd = new FolderBrowserDialog())
                {
                    fbd.Description = L10n.T("Выберите папку для установки PC Control:", "Виберіть теку для встановлення PC Control:", "Choose the folder to install PC Control in:");
                    if (fbd.ShowDialog() == DialogResult.OK) _txtTargetDir.Text = fbd.SelectedPath;
                }
            };
            cardDir.Controls.Add(_btnBrowse);
            _pnlStep1.Controls.Add(cardDir);

            // Card 2: Shortcuts & Launch Options
            var cardOpts = new CardPanel
            {
                Location = new Point(0, 122),
                Size = new Size(608, 204),
                SectionTitle = L10n.T("Дополнительные параметры", "Додаткові параметри", "Installation Options")
            };

            _chkDesktop = new StyledCheckBox
            {
                Text = L10n.T("Создать ярлык на Рабочем столе", "Створити ярлик на Робочому столі", "Create a desktop shortcut"),
                Checked = true,
                Location = new Point(16, 36),
                Size = new Size(576, 36),
                Font = new Font("Segoe UI", 9.25f, FontStyle.Regular)
            };
            cardOpts.Controls.Add(_chkDesktop);

            _chkStartMenu = new StyledCheckBox
            {
                Text = L10n.T("Создать ярлык в меню «Пуск»", "Створити ярлик у меню «Пуск»", "Create a Start menu shortcut"),
                Checked = true,
                Location = new Point(16, 76),
                Size = new Size(576, 36),
                Font = new Font("Segoe UI", 9.25f, FontStyle.Regular)
            };
            cardOpts.Controls.Add(_chkStartMenu);

            _chkStartup = new StyledCheckBox
            {
                Text = L10n.T("Запускать PC Control автоматически при входе в систему", "Запускати PC Control автоматично під час входу в систему", "Start PC Control automatically when I sign in"),
                Checked = false,
                Location = new Point(16, 116),
                Size = new Size(576, 36),
                Font = new Font("Segoe UI", 9.25f, FontStyle.Regular)
            };
            cardOpts.Controls.Add(_chkStartup);

            _chkLaunchNow = new StyledCheckBox
            {
                Text = L10n.T("Запустить PC Control после завершения установки", "Запустити PC Control після завершення встановлення", "Launch PC Control when setup finishes"),
                Checked = true,
                IsAccentRow = true,
                Location = new Point(16, 156),
                Size = new Size(576, 36),
                Font = new Font("Segoe UI", 9.25f, FontStyle.Bold)
            };
            cardOpts.Controls.Add(_chkLaunchNow);

            _pnlStep1.Controls.Add(cardOpts);
            Controls.Add(_pnlStep1);

            // Container Panel 2: Progress (Step 2)
            _pnlStep2 = new Panel
            {
                Location = new Point(26, 96),
                Size = new Size(608, 330),
                BackColor = Color.Transparent,
                Visible = false
            };

            var cardProgress = new CardPanel
            {
                Location = new Point(0, 0),
                Size = new Size(608, 326),
                SectionTitle = L10n.T("Установка компонентов", "Встановлення компонентів", "Installing Components")
            };

            _lblProgressTitle = new Label
            {
                Text = L10n.T("Выполняется установка файлов приложения...", "Встановлення файлів застосунку...", "Installing the application files..."),
                Location = new Point(20, 42),
                Size = new Size(490, 26),
                Font = new Font("Segoe UI", 11.5f, FontStyle.Bold),
                ForeColor = ColText,
                BackColor = Color.Transparent
            };
            cardProgress.Controls.Add(_lblProgressTitle);

            _lblPercent = new Label
            {
                Text = "0%",
                Location = new Point(514, 42),
                Size = new Size(74, 26),
                TextAlign = ContentAlignment.MiddleRight,
                Font = new Font("Segoe UI", 11.5f, FontStyle.Bold),
                ForeColor = ColBrandRed,
                BackColor = Color.Transparent
            };
            cardProgress.Controls.Add(_lblPercent);

            _progressBar = new StyledProgressBar
            {
                Location = new Point(20, 78),
                Size = new Size(568, 14),
                Style = ProgressBarStyle.Continuous,
                Value = 0
            };
            cardProgress.Controls.Add(_progressBar);

            var statusFrame = new CardPanel
            {
                Location = new Point(20, 108),
                Size = new Size(568, 86),
                SectionTitle = L10n.T("Текущая операция", "Поточна операція", "Current Operation")
            };

            _lblStatus = new Label
            {
                Text = L10n.T("Подготовка...", "Підготовка...", "Preparing..."),
                Location = new Point(18, 36),
                Size = new Size(532, 38),
                Font = new Font("Consolas", 9f, FontStyle.Regular),
                ForeColor = Color.FromArgb(208, 213, 222),
                BackColor = Color.Transparent
            };
            statusFrame.Controls.Add(_lblStatus);
            cardProgress.Controls.Add(statusFrame);

            var summaryFrame = new CardPanel
            {
                Location = new Point(20, 206),
                Size = new Size(568, 100),
                SectionTitle = L10n.T("Контроль целостности", "Контроль цілісності", "Integrity Verification")
            };

            _lblInstallSummary = new Label
            {
                Text = L10n.T(
                    "Все файлы распаковываются с проверкой контрольных сумм SHA-256 и созданием манифеста install_manifest.json для безопасного обновления и чистого удаления.",
                    "Усі файли розпаковуються з перевіркою контрольних сум SHA-256 і створенням маніфесту install_manifest.json для безпечного оновлення та чистого видалення.",
                    "All files are extracted with SHA-256 checksum verification and an install_manifest.json manifest for safe updates and clean uninstallation."),
                Location = new Point(18, 36),
                Size = new Size(532, 52),
                Font = new Font("Segoe UI", 8.75f, FontStyle.Regular),
                ForeColor = ColSubtext,
                BackColor = Color.Transparent
            };
            summaryFrame.Controls.Add(_lblInstallSummary);
            cardProgress.Controls.Add(summaryFrame);

            _pnlStep2.Controls.Add(cardProgress);
            Controls.Add(_pnlStep2);

            // Bottom Footer Buttons
            int btnY = 450;
            _btnInstall = new StyledButton
            {
                Text = L10n.T("Установить", "Встановити", "Install"),
                IsPrimary = true,
                Size = new Size(146, 38),
                Location = new Point(376, btnY),
                BackColor = ColBrandRed,
                ForeColor = Color.White,
                Font = new Font("Segoe UI", 10f, FontStyle.Bold)
            };
            _btnInstall.Click += (s, e) => StartInstallation();
            Controls.Add(_btnInstall);

            _btnCancel = new StyledButton
            {
                Text = L10n.T("Отмена", "Скасувати", "Cancel"),
                Size = new Size(102, 38),
                Location = new Point(532, btnY),
                BackColor = ColSurface2,
                ForeColor = ColText,
                Font = new Font("Segoe UI", 9.5f, FontStyle.Bold)
            };
            _btnCancel.Click += OnCancelOrDoneClick;
            Controls.Add(_btnCancel);

            ActiveControl = _btnInstall;
        }

        private void OnCancelOrDoneClick(object sender, EventArgs e)
        {
            if (_installFinished && !_opts.NoRun)
            {
                try
                {
                    string launcher = Path.Combine(_opts.TargetDir, "Launcher.exe");
                    if (File.Exists(launcher)) Process.Start(launcher);
                }
                catch { }
            }
            Close();
        }

        private void StartInstallation()
        {
            string target = _txtTargetDir.Text.Trim();
            if (string.IsNullOrEmpty(target))
            {
                MessageBox.Show(L10n.T("Укажите папку для установки.", "Вкажіть теку для встановлення.", "Choose an install folder."), "PC Control Setup", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }

            string valErr;
            string normPath;
            if (!SetupEngine.ValidateInstallDirectory(target, out valErr, out normPath))
            {
                MessageBox.Show(valErr, "PC Control Setup", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return;
            }

            _opts.TargetDir = normPath;
            _txtTargetDir.Text = normPath;
            _opts.CreateDesktopShortcut = _chkDesktop.Checked;
            _opts.CreateStartMenuShortcut = _chkStartMenu.Checked;
            _opts.CreateStartupShortcut = _chkStartup.Checked;
            _opts.NoRun = !_chkLaunchNow.Checked;

            _pnlStep1.Visible = false;
            _pnlStep2.Visible = true;
            _btnInstall.Enabled = false;
            _btnCancel.Enabled = false;

            var t = new Thread(() => {
                string error;
                bool ok = RunInstallSequence(_opts, (msg, pct) => {
                    if (InvokeRequired)
                    {
                        Invoke(new Action(() => {
                            int clamped = Math.Min(100, Math.Max(0, pct));
                            _lblStatus.Text = msg;
                            _progressBar.Value = clamped;
                            if (_lblPercent != null) _lblPercent.Text = clamped + "%";
                        }));
                    }
                }, out error);

                if (InvokeRequired)
                {
                    Invoke(new Action(() => {
                        if (ok)
                        {
                            _installFinished = true;
                            _lblProgressTitle.Text = L10n.T("Установка успешно завершена!", "Встановлення успішно завершено!", "Setup completed successfully!");
                            _lblStatus.Text = L10n.T("Готово: ", "Готово: ", "Ready: ") + _opts.TargetDir;
                            _progressBar.Value = 100;
                            if (_lblPercent != null)
                            {
                                _lblPercent.Text = "100%";
                                _lblPercent.ForeColor = ColOkGreen;
                            }
                            _btnInstall.Visible = false;
                            _btnCancel.Text = L10n.T("Готово", "Готово", "Done");
                            _btnCancel.Size = new Size(140, 38);
                            _btnCancel.Location = new Point(494, 450);
                            _btnCancel.Enabled = true;
                            _btnCancel.BackColor = Color.FromArgb(22, 163, 74);
                        }
                        else
                        {
                            MessageBox.Show(L10n.T("Ошибка во время установки:", "Помилка під час встановлення:", "Setup error:") + "\n" + error, "PC Control Setup", MessageBoxButtons.OK, MessageBoxIcon.Error);
                            _btnCancel.Enabled = true;
                        }
                    }));
                }
            });
            t.IsBackground = true;
            t.Start();
        }

        public static bool RunInstallSequence(InstallerOptions opts, Action<string, int> progress, out string error)
        {
            error = null;
            string target = Path.GetFullPath(opts.TargetDir);
            progress(L10n.T("Чтение установочного пакета...", "Читання інсталяційного пакета...", "Reading the setup package..."), 5);
            if (opts.DryRun) return DryRunPlan(opts, target, progress, out error);

            Stream payload = SetupEngine.GetPayloadStream();
            if (payload == null)
            {
                error = L10n.T("Не удалось обнаружить установочный архив программы.", "Не вдалося знайти інсталяційний архів програми.", "The setup archive of the program was not found.");
                return false;
            }

            using (payload)
            {
                if (!SetupEngine.ExtractPayload(payload, target, progress, out error))
                {
                    return false;
                }
            }

            progress(L10n.T("Создание ярлыков...", "Створення ярлиців...", "Creating shortcuts..."), 90);
            string launcherExe = Path.Combine(target, "Launcher.exe");
            string iconPath = Path.Combine(target, "pc_control.ico");
            // В песочнице (тесты) ярлыки создаются внутри неё: раньше тесты перезаписывали
            // настоящие ярлыки «PC Control» на рабочем столе и в меню «Пуск» пользователя.
            bool sandboxed = !string.IsNullOrEmpty(opts.SandboxDir);
            Func<Environment.SpecialFolder, string, string> folderOf = (sf, sub) =>
            {
                if (!sandboxed)
                {
                    // QA П-5: an empty special folder (unusual profile) made Path.Combine("", …) write the
                    // shortcuts into the CURRENT directory. Such a shortcut is skipped with a warning.
                    string f = Environment.GetFolderPath(sf, Environment.SpecialFolderOption.Create);
                    if (string.IsNullOrEmpty(f) || !Path.IsPathRooted(f))
                    {
                        progress(string.Format(L10n.T("ПРЕДУПРЕЖДЕНИЕ: папка Windows «{0}» не найдена — ярлык не создан.", "ПОПЕРЕДЖЕННЯ: теку Windows «{0}» не знайдено — ярлик не створено.", "WARNING: Windows folder {0} not found, shortcut skipped."), sf), 92);
                        return null;
                    }
                    return f;
                }
                string d = Path.Combine(opts.SandboxDir, sub);
                Directory.CreateDirectory(d);
                return d;
            };

            string desktopDir = opts.CreateDesktopShortcut ? folderOf(Environment.SpecialFolder.DesktopDirectory, "desktop") : null;
            if (desktopDir != null)
            {
                string lnk = Path.Combine(desktopDir, "PC Control.lnk");
                ShellHelper.CreateShortcut(lnk, launcherExe, target, iconPath, "PC Control Center");
            }

            string programs = opts.CreateStartMenuShortcut ? folderOf(Environment.SpecialFolder.Programs, "start_menu") : null;
            if (programs != null)
            {
                string startDir = Path.Combine(programs, "PC Control");
                Directory.CreateDirectory(startDir);
                string lnk = Path.Combine(startDir, "PC Control.lnk");
                ShellHelper.CreateShortcut(lnk, launcherExe, target, iconPath, "PC Control Center");

                // QA П-11: the shortcut name follows the Windows UI language. Names of an earlier
                // install in another language are removed, so the folder has exactly one.
                foreach (string oldName in L10n.UninstallShortcutNames)
                {
                    try { File.Delete(Path.Combine(startDir, oldName + ".lnk")); } catch { }
                }
                string uninstLnk = Path.Combine(startDir, L10n.T("Удалить PC Control", "Видалити PC Control", "Uninstall PC Control") + ".lnk");
                string uninstExe = ShellHelper.PrimaryUninstaller(target);
                ShellHelper.CreateShortcut(uninstLnk, uninstExe, target, iconPath,
                    L10n.T("Удаление PC Control", "Видалення PC Control", "Uninstall PC Control"));
            }

            string startup = opts.CreateStartupShortcut ? folderOf(Environment.SpecialFolder.Startup, "startup") : null;
            if (startup != null)
            {
                string lnk = Path.Combine(startup, "PC_Control_Server.lnk");
                string pywExe = Path.Combine(target, "runtime", "pythonw.exe");
                string manageScript = Path.Combine(target, "scripts", "manage_server.py");
                if (File.Exists(pywExe) && File.Exists(manageScript))
                {
                    ShellHelper.CreateShortcut(lnk, pywExe, target, iconPath, "PC Control Server Auto-Start",
                        "-E -s \"" + manageScript + "\" autostart");
                }
                else
                {
                    ShellHelper.CreateShortcut(lnk, launcherExe, target, iconPath, "PC Control Server Auto-Start");
                }
            }

            progress(L10n.T("Регистрация программы в Windows...", "Реєстрація програми у Windows...", "Registering the program in Windows..."), 98);
            ShellHelper.RegisterUninstall(target, "2.5.2", !string.IsNullOrEmpty(opts.SandboxDir), opts.SandboxDir);
            ShellHelper.RemoveLegacyUninstaller(target);

            progress(L10n.T("Установка завершена.", "Встановлення завершено.", "Setup finished."), 100);
            return true;
        }

        /// QA П-6: --dry-run reads and checks the payload and prints what would be done; nothing is
        /// written (no files, shortcuts, registry).
        static bool DryRunPlan(InstallerOptions opts, string target, Action<string, int> progress, out string error)
        {
            error = null;
            Stream payload = SetupEngine.GetPayloadStream();
            if (payload == null)
            {
                error = L10n.T("Не удалось обнаружить установочный архив программы.", "Не вдалося знайти інсталяційний архів програми.", "The setup archive of the program was not found.");
                return false;
            }
            int files = 0, longest = 0;
            long bytes = 0;
            using (payload)
            using (var archive = new ZipArchive(payload, ZipArchiveMode.Read))
            {
                foreach (var entry in archive.Entries)
                {
                    if (string.IsNullOrEmpty(entry.Name)) continue;
                    string rel = entry.FullName;
                    if (rel.StartsWith("PC_Control/", StringComparison.OrdinalIgnoreCase)) rel = rel.Substring(11);
                    files++;
                    bytes += entry.Length;
                    longest = Math.Max(longest, Path.Combine(target, rel.Replace('/', '\\')).Length);
                }
            }
            progress(string.Format(L10n.T("[dry-run] Файлов к установке: {0} ({1} МБ) в {2}", "[dry-run] Файлів до встановлення: {0} ({1} МБ) у {2}", "[dry-run] Files to install: {0} ({1} MB) into {2}"), files, bytes / (1024 * 1024), target), 40);
            progress(string.Format(L10n.T("[dry-run] Самый длинный путь: {0} символов", "[dry-run] Найдовший шлях: {0} символів", "[dry-run] Longest path: {0} characters"), longest), 50);
            progress(string.Format(L10n.T("[dry-run] Ярлыки: рабочий стол={0}, меню «Пуск»={1}, автозапуск={2}", "[dry-run] Ярлики: робочий стіл={0}, меню «Пуск»={1}, автозапуск={2}", "[dry-run] Shortcuts: desktop={0}, Start menu={1}, startup={2}"), opts.CreateDesktopShortcut, opts.CreateStartMenuShortcut, opts.CreateStartupShortcut), 70);
            progress(L10n.T("[dry-run] Регистрация в «Программы и компоненты»: HKCU\\...\\Uninstall\\PC Control", "[dry-run] Реєстрація в «Програми та засоби»: HKCU\\...\\Uninstall\\PC Control", "[dry-run] Registration in Apps & features: HKCU\\...\\Uninstall\\PC Control"), 90);
            progress(L10n.T("[dry-run] Ничего не изменено.", "[dry-run] Нічого не змінено.", "[dry-run] Nothing was changed."), 100);
            return true;
        }
    }

    public static class Program
    {
        [STAThread]
        public static int Main(string[] args)
        {
            var opts = new InstallerOptions();

            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i];
                string al = a.ToLowerInvariant();
                if (al == "/silent" || al == "/verysilent" || al == "--silent" || al == "-s")
                {
                    opts.Silent = true;
                }
                else if (al == "/norun" || al == "--no-run")
                {
                    opts.NoRun = true;
                }
                else if (al == "--dry-run")
                {
                    opts.DryRun = true;
                }
                else if ((al == "/dir" || al == "--dir") && i + 1 < args.Length)
                {
                    opts.TargetDir = args[++i].Trim('"');
                }
                else if (al.StartsWith("/dir="))
                {
                    opts.TargetDir = a.Substring(5).Trim('"');
                }
                else if (al == "--sandbox-dir" && i + 1 < args.Length)
                {
                    opts.SandboxDir = args[++i].Trim('"');
                }
                else if (al == "--report-file" && i + 1 < args.Length)
                {
                    opts.ReportFile = args[++i].Trim('"');
                }
                else if (al == "/?" || al == "--help" || al == "-h")
                {
                    SetupEngine.EnsureConsoleOutput();
                    Console.WriteLine("PC Control Setup");
                    Console.WriteLine("Usage: PC-Control-Setup.exe [/SILENT] [/DIR=\"path\"] [/NORUN]");
                    return 0;
                }
            }

            if (string.IsNullOrEmpty(opts.TargetDir))
            {
                opts.TargetDir = !string.IsNullOrEmpty(opts.SandboxDir)
                    ? Path.Combine(opts.SandboxDir, "installed_app")
                    : SetupEngine.GetDefaultInstallDir();
            }

            string valErr;
            string normPath;
            if (!SetupEngine.ValidateInstallDirectory(opts.TargetDir, out valErr, out normPath))
            {
                if (opts.Silent)
                {
                    SetupEngine.EnsureConsoleOutput();
                    Console.WriteLine("ERROR: " + valErr);
                    return 1;
                }
            }
            else
            {
                opts.TargetDir = normPath;
            }

            if (!opts.Silent)
            {
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                Application.Run(new SetupWizardForm(opts));
                return 0;
            }

            SetupEngine.EnsureConsoleOutput();
            Console.WriteLine("Starting PC Control silent installation...");
            Console.WriteLine("Target directory: " + opts.TargetDir);

            string error;
            bool ok = SetupWizardForm.RunInstallSequence(opts, (msg, pct) => {
                Console.WriteLine(string.Format("[{0}%] {1}", pct, msg));
            }, out error);

            if (!ok)
            {
                Console.WriteLine("ERROR: " + error);
                return 1;
            }

            Console.WriteLine(opts.DryRun ? "Dry run finished: nothing was installed." : "Installation successfully completed.");
            if (!opts.NoRun && !opts.DryRun && string.IsNullOrEmpty(opts.SandboxDir))
            {
                string launcher = Path.Combine(opts.TargetDir, "Launcher.exe");
                if (File.Exists(launcher)) Process.Start(launcher);
            }
            return 0;
        }
    }
}

// QA П-11: installer texts in the Windows UI language (uk / ru, otherwise English), as Launcher /
// Uninstall do (QA L-16).
static class L10n
{
    public static string T(string ru, string uk, string en)
    {
        string l = System.Globalization.CultureInfo.CurrentUICulture.TwoLetterISOLanguageName;
        if (l == "ru") return ru;
        if (l == "uk") return uk;
        return en;
    }

    // every name the Start menu uninstall shortcut had (2.5.0 and older: Russian only)
    public static readonly string[] UninstallShortcutNames = { "Удалить PC Control", "Видалити PC Control", "Uninstall PC Control" };
}
