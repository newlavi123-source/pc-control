using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Net.Sockets;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: AssemblyTitle("PC Control Uninstaller")]
[assembly: AssemblyProduct("PC Control")]
[assembly: AssemblyDescription("PC Control Safe Uninstaller and System State Rollback")]
[assembly: AssemblyCompany("PC Control")]
[assembly: AssemblyVersion("2.5.2.0")]
[assembly: AssemblyFileVersion("2.5.2.0")]

namespace PCControl
{
    #region Minimal Standalone JSON Parser & Serializer
    public class JsonValue
    {
        public enum JsonType { Null, Boolean, Number, String, Array, Object }
        public JsonType Type { get; set; }
        public object Raw { get; set; }

        public bool AsBool { get { return Raw is bool ? (bool)Raw : false; } }
        public string AsString { get { return Raw != null ? Raw.ToString() : null; } }
        public double AsNumber { get { return Raw is double ? (double)Raw : 0; } }
        public int AsInt { get { return Raw != null ? Convert.ToInt32(Raw) : 0; } }
        public List<JsonValue> AsList { get { return Raw as List<JsonValue>; } }
        public Dictionary<string, JsonValue> AsObject { get { return Raw as Dictionary<string, JsonValue>; } }

        public JsonValue this[string key]
        {
            get
            {
                if (Type == JsonType.Object && AsObject != null && AsObject.ContainsKey(key))
                    return AsObject[key];
                return null;
            }
            set
            {
                if (Type != JsonType.Object)
                {
                    Type = JsonType.Object;
                    Raw = new Dictionary<string, JsonValue>(StringComparer.OrdinalIgnoreCase);
                }
                AsObject[key] = value;
            }
        }

        public JsonValue this[int index]
        {
            get
            {
                if (Type == JsonType.Array && AsList != null && index >= 0 && index < AsList.Count)
                    return AsList[index];
                return null;
            }
        }

        public bool ContainsKey(string key)
        {
            return Type == JsonType.Object && AsObject != null && AsObject.ContainsKey(key);
        }

        public static JsonValue Null { get { return new JsonValue { Type = JsonType.Null, Raw = null }; } }
        public static JsonValue From(bool value) { return new JsonValue { Type = JsonType.Boolean, Raw = value }; }
        public static JsonValue From(int value) { return new JsonValue { Type = JsonType.Number, Raw = (double)value }; }
        public static JsonValue From(double value) { return new JsonValue { Type = JsonType.Number, Raw = value }; }
        public static JsonValue From(string value) { return value == null ? Null : new JsonValue { Type = JsonType.String, Raw = value }; }
        public static JsonValue NewObject() { return new JsonValue { Type = JsonType.Object, Raw = new Dictionary<string, JsonValue>(StringComparer.OrdinalIgnoreCase) }; }
        public static JsonValue NewArray() { return new JsonValue { Type = JsonType.Array, Raw = new List<JsonValue>() }; }

        public static JsonValue Parse(string json)
        {
            if (string.IsNullOrEmpty(json)) return null;
            int pos = 0;
            SkipWhitespace(json, ref pos);
            return ParseValue(json, ref pos);
        }

        private static void SkipWhitespace(string s, ref int p)
        {
            while (p < s.Length && (s[p] == ' ' || s[p] == '\t' || s[p] == '\r' || s[p] == '\n'))
                p++;
        }

        private static JsonValue ParseValue(string s, ref int p)
        {
            SkipWhitespace(s, ref p);
            if (p >= s.Length) return null;

            char c = s[p];
            if (c == '{') return ParseObject(s, ref p);
            if (c == '[') return ParseArray(s, ref p);
            if (c == '"') return ParseString(s, ref p);
            if (c == 't' || c == 'T' || c == 'f' || c == 'F') return ParseBoolean(s, ref p);
            if (c == 'n' || c == 'N') return ParseNull(s, ref p);
            if (c == '-' || (c >= '0' && c <= '9')) return ParseNumber(s, ref p);

            return null;
        }

        private static JsonValue ParseObject(string s, ref int p)
        {
            p++; // skip '{'
            var dict = new Dictionary<string, JsonValue>(StringComparer.OrdinalIgnoreCase);
            while (p < s.Length)
            {
                SkipWhitespace(s, ref p);
                if (p < s.Length && s[p] == '}') { p++; return new JsonValue { Type = JsonType.Object, Raw = dict }; }
                if (p < s.Length && s[p] == ',') { p++; continue; }

                JsonValue keyVal = ParseString(s, ref p);
                if (keyVal == null) break;
                string key = keyVal.AsString;

                SkipWhitespace(s, ref p);
                if (p < s.Length && s[p] == ':') p++;

                JsonValue val = ParseValue(s, ref p);
                dict[key] = val;

                SkipWhitespace(s, ref p);
                if (p < s.Length && s[p] == ',') p++;
            }
            return new JsonValue { Type = JsonType.Object, Raw = dict };
        }

        private static JsonValue ParseArray(string s, ref int p)
        {
            p++; // skip '['
            var list = new List<JsonValue>();
            while (p < s.Length)
            {
                SkipWhitespace(s, ref p);
                if (p < s.Length && s[p] == ']') { p++; return new JsonValue { Type = JsonType.Array, Raw = list }; }
                if (p < s.Length && s[p] == ',') { p++; continue; }

                JsonValue val = ParseValue(s, ref p);
                if (val != null) list.Add(val);

                SkipWhitespace(s, ref p);
                if (p < s.Length && s[p] == ',') p++;
            }
            return new JsonValue { Type = JsonType.Array, Raw = list };
        }

        private static JsonValue ParseString(string s, ref int p)
        {
            if (p >= s.Length || s[p] != '"') return null;
            p++; // skip quote
            var sb = new StringBuilder();
            while (p < s.Length)
            {
                char c = s[p++];
                if (c == '"') return new JsonValue { Type = JsonType.String, Raw = sb.ToString() };
                if (c == '\\' && p < s.Length)
                {
                    char esc = s[p++];
                    if (esc == '"') sb.Append('"');
                    else if (esc == '\\') sb.Append('\\');
                    else if (esc == '/') sb.Append('/');
                    else if (esc == 'b') sb.Append('\b');
                    else if (esc == 'f') sb.Append('\f');
                    else if (esc == 'n') sb.Append('\n');
                    else if (esc == 'r') sb.Append('\r');
                    else if (esc == 't') sb.Append('\t');
                    else if (esc == 'u' && p + 4 <= s.Length)
                    {
                        string hex = s.Substring(p, 4);
                        p += 4;
                        sb.Append((char)Convert.ToInt32(hex, 16));
                    }
                    else sb.Append(esc);
                }
                else sb.Append(c);
            }
            return new JsonValue { Type = JsonType.String, Raw = sb.ToString() };
        }

        private static JsonValue ParseBoolean(string s, ref int p)
        {
            if (p + 4 <= s.Length && string.Compare(s.Substring(p, 4), "true", true) == 0)
            {
                p += 4;
                return new JsonValue { Type = JsonType.Boolean, Raw = true };
            }
            if (p + 5 <= s.Length && string.Compare(s.Substring(p, 5), "false", true) == 0)
            {
                p += 5;
                return new JsonValue { Type = JsonType.Boolean, Raw = false };
            }
            return null;
        }

        private static JsonValue ParseNull(string s, ref int p)
        {
            if (p + 4 <= s.Length && string.Compare(s.Substring(p, 4), "null", true) == 0)
            {
                p += 4;
                return Null;
            }
            return null;
        }

        private static JsonValue ParseNumber(string s, ref int p)
        {
            int start = p;
            if (s[p] == '-') p++;
            while (p < s.Length && (char.IsDigit(s[p]) || s[p] == '.' || s[p] == 'e' || s[p] == 'E' || s[p] == '+' || s[p] == '-'))
            {
                if ((s[p] == '+' || s[p] == '-') && p > start && s[p - 1] != 'e' && s[p - 1] != 'E')
                    break;
                p++;
            }
            string numStr = s.Substring(start, p - start);
            double val;
            if (double.TryParse(numStr, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out val))
                return new JsonValue { Type = JsonType.Number, Raw = val };
            return null;
        }

        public override string ToString()
        {
            return ToJsonString(0);
        }

        public string ToJsonString(int indent)
        {
            var sb = new StringBuilder();
            SerializeValue(this, sb, indent, 0);
            return sb.ToString();
        }

        private static void SerializeValue(JsonValue v, StringBuilder sb, int indent, int depth)
        {
            if (v == null || v.Type == JsonType.Null) { sb.Append("null"); return; }
            if (v.Type == JsonType.Boolean) { sb.Append(v.AsBool ? "true" : "false"); return; }
            if (v.Type == JsonType.Number) { sb.Append(Convert.ToString(v.Raw, System.Globalization.CultureInfo.InvariantCulture)); return; }
            if (v.Type == JsonType.String)
            {
                sb.Append('"');
                foreach (char c in v.AsString)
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
                sb.Append('"');
                return;
            }
            if (v.Type == JsonType.Array)
            {
                var list = v.AsList;
                if (list == null || list.Count == 0) { sb.Append("[]"); return; }
                sb.Append('[');
                if (indent > 0) sb.AppendLine();
                for (int i = 0; i < list.Count; i++)
                {
                    if (indent > 0) sb.Append(new string(' ', (depth + 1) * indent));
                    SerializeValue(list[i], sb, indent, depth + 1);
                    if (i < list.Count - 1) sb.Append(',');
                    if (indent > 0) sb.AppendLine();
                }
                if (indent > 0) sb.Append(new string(' ', depth * indent));
                sb.Append(']');
                return;
            }
            if (v.Type == JsonType.Object)
            {
                var dict = v.AsObject;
                if (dict == null || dict.Count == 0) { sb.Append("{}"); return; }
                sb.Append('{');
                if (indent > 0) sb.AppendLine();
                int idx = 0;
                foreach (var kvp in dict)
                {
                    if (indent > 0) sb.Append(new string(' ', (depth + 1) * indent));
                    SerializeValue(JsonValue.From(kvp.Key), sb, 0, 0);
                    sb.Append(": ");
                    SerializeValue(kvp.Value, sb, indent, depth + 1);
                    if (idx < dict.Count - 1) sb.Append(',');
                    if (indent > 0) sb.AppendLine();
                    idx++;
                }
                if (indent > 0) sb.Append(new string(' ', depth * indent));
                sb.Append('}');
                return;
            }
        }
    }
    #endregion

    #region Operation Models and Journal Status
    public enum ConflictResolutionPolicy
    {
        Keep,       // Safe default: leave user's manual change untouched
        Restore     // Explicitly requested: force restoration to pre-install original
    }

    public class ComponentPlan
    {
        public string ComponentId;
        public string Category;
        public string Description;
        public bool ExistedBefore;
        public object OriginalValue;
        public object AppliedValue;
        public object CurrentValue;
        public bool HasConflict;
        public string PlannedAction;
        public string ExecutionResult;
    }

    public class UninstallOptions
    {
        public bool Silent = false;
        public bool DryRun = false;
        public string SandboxDir = null;
        public ConflictResolutionPolicy ConflictPolicy = ConflictResolutionPolicy.Keep;
        public bool KeepUserData = false;
        public string ReportFile = null;
        public bool NoSelfDelete = false;
        public bool RestoreSystemSettings = true;
        public bool RemoveShortcuts = true;
        public bool CleanLocalAppCache = true;
    }
    #endregion

    public static class UninstallerEngine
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
                {
                    Console.SetOut(new StreamWriter(stdOut, new UTF8Encoding(false)) { AutoFlush = true });
                }
                var stdErr = Console.OpenStandardError();
                if (stdErr != null && stdErr != Stream.Null)
                {
                    Console.SetError(new StreamWriter(stdErr, new UTF8Encoding(false)) { AutoFlush = true });
                }
            }
            catch { }
        }

        public static bool IsAdministrator()
        {
            try
            {
                var identity = WindowsIdentity.GetCurrent();
                var principal = new WindowsPrincipal(identity);
                return principal.IsInRole(WindowsBuiltInRole.Administrator);
            }
            catch { return false; }
        }

        public static string ResolveBaseDir(UninstallOptions opts)
        {
            if (!string.IsNullOrEmpty(opts.SandboxDir))
            {
                return Path.GetFullPath(opts.SandboxDir);
            }
            return Path.GetFullPath(AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\', '/'));
        }

        public static JsonValue LoadJournal(string baseDir, UninstallOptions opts, out string journalStatus, out string journalPathUsed)
        {
            journalStatus = "missing";
            journalPathUsed = null;

            List<string> candidatePaths = new List<string>();
            candidatePaths.Add(Path.Combine(baseDir, "logs", "system_state_journal.json"));

            if (!string.IsNullOrEmpty(opts.SandboxDir))
            {
                candidatePaths.Add(Path.Combine(opts.SandboxDir, "localappdata", "PCControl", "system_state_journal.json"));
            }
            else
            {
                string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                if (!string.IsNullOrEmpty(localApp))
                {
                    candidatePaths.Add(Path.Combine(localApp, "PCControl", "system_state_journal.json"));
                }
            }

            for (int ci = 0; ci < candidatePaths.Count; ci++)
            {
                string path = candidatePaths[ci];
                if (File.Exists(path))
                {
                    try
                    {
                        string content = File.ReadAllText(path, Encoding.UTF8);
                        JsonValue parsed = JsonValue.Parse(content);
                        if (parsed != null && parsed.Type == JsonValue.JsonType.Object && parsed.ContainsKey("entries"))
                        {
                            // Копия журнала в %LOCALAPPDATA%\PCControl общая для всех установок на ПК.
                            // Раньше деинсталлятор копии без своего журнала брал её и удалял правила
                            // брандмауэра ДРУГОЙ установки. Теперь — только если журнал этой папки.
                            if (ci > 0 && !JournalBelongsTo(parsed, baseDir))
                            {
                                string other = parsed["install_dir"] != null ? parsed["install_dir"].AsString : "";
                                if (!string.IsNullOrEmpty(other) && IsPcControlInstall(other)) OtherInstallDir = other;
                                continue;
                            }
                            journalPathUsed = path;
                            journalStatus = "ok";
                            return parsed;
                        }
                        journalPathUsed = path;
                        journalStatus = "corrupted";
                    }
                    catch
                    {
                        journalPathUsed = path;
                        journalStatus = "corrupted";
                    }
                }
            }

            return null;
        }

        // Другая (существующая) установка PC Control на этом ПК: её общие правила брандмауэра
        // («PC Control Server» …) и общий кэш %LOCALAPPDATA%\PCControl не трогаем.
        public static string OtherInstallDir = null;

        public static bool JournalBelongsTo(JsonValue journal, string baseDir)
        {
            try
            {
                string dir = journal["install_dir"] != null ? journal["install_dir"].AsString : null;
                if (string.IsNullOrEmpty(dir)) return false;
                return string.Equals(Path.GetFullPath(dir).TrimEnd('\\', '/'), Path.GetFullPath(baseDir).TrimEnd('\\', '/'), StringComparison.OrdinalIgnoreCase);
            }
            catch { return false; }
        }

        public static bool IsPcControlInstall(string dir)
        {
            try
            {
                return Directory.Exists(dir) && File.Exists(Path.Combine(dir, "server.py")) && Directory.Exists(Path.Combine(dir, "scripts"));
            }
            catch { return false; }
        }

        #region Mock / Real System Accessors
        private static string GetSandboxStateFile(string sandboxDir)
        {
            return Path.Combine(sandboxDir, "mock_windows_state.json");
        }

        public static JsonValue LoadSandboxState(string sandboxDir)
        {
            string file = GetSandboxStateFile(sandboxDir);
            if (File.Exists(file))
            {
                try
                {
                    return JsonValue.Parse(File.ReadAllText(file, Encoding.UTF8));
                }
                catch { }
            }
            var root = JsonValue.NewObject();
            root["registry"] = JsonValue.NewObject();
            root["firewall_rules"] = JsonValue.NewObject();
            root["shortcuts"] = JsonValue.NewObject();
            return root;
        }

        public static void SaveSandboxState(string sandboxDir, JsonValue state)
        {
            string file = GetSandboxStateFile(sandboxDir);
            Directory.CreateDirectory(Path.GetDirectoryName(file));
            File.WriteAllText(file, state.ToJsonString(2), new UTF8Encoding(false));
        }

        public static bool QueryRegistryDword(string hive, string subkey, string valName, UninstallOptions opts, out bool keyExists, out bool valExists, out int value)
        {
            keyExists = false;
            valExists = false;
            value = 0;

            if (!string.IsNullOrEmpty(opts.SandboxDir))
            {
                var sbState = LoadSandboxState(opts.SandboxDir);
                string fullKey = hive + "\\" + subkey;
                if (sbState["registry"] != null && sbState["registry"].ContainsKey(fullKey))
                {
                    var kObj = sbState["registry"][fullKey];
                    keyExists = kObj["key_exists"] != null && kObj["key_exists"].AsBool;
                    if (kObj["values"] != null && kObj["values"].ContainsKey(valName))
                    {
                        valExists = true;
                        value = kObj["values"][valName].AsInt;
                        return true;
                    }
                }
                return keyExists;
            }

            try
            {
                RegistryKey root = hive.ToUpper() == "HKLM" ? Registry.LocalMachine : Registry.CurrentUser;
                using (RegistryKey k = root.OpenSubKey(subkey, false))
                {
                    if (k == null) return false;
                    keyExists = true;
                    object obj = k.GetValue(valName, null);
                    if (obj != null)
                    {
                        valExists = true;
                        value = Convert.ToInt32(obj);
                        return true;
                    }
                }
            }
            catch { }
            return keyExists;
        }

        public static void SetRegistryDword(string hive, string subkey, string valName, int value, UninstallOptions opts)
        {
            if (opts.DryRun) return;

            if (!string.IsNullOrEmpty(opts.SandboxDir))
            {
                var sbState = LoadSandboxState(opts.SandboxDir);
                string fullKey = hive + "\\" + subkey;
                if (sbState["registry"] == null) sbState["registry"] = JsonValue.NewObject();
                if (sbState["registry"][fullKey] == null) sbState["registry"][fullKey] = JsonValue.NewObject();
                sbState["registry"][fullKey]["key_exists"] = JsonValue.From(true);
                if (sbState["registry"][fullKey]["values"] == null) sbState["registry"][fullKey]["values"] = JsonValue.NewObject();
                sbState["registry"][fullKey]["values"][valName] = JsonValue.From(value);
                SaveSandboxState(opts.SandboxDir, sbState);
                return;
            }

            RegistryKey root = hive.ToUpper() == "HKLM" ? Registry.LocalMachine : Registry.CurrentUser;
            using (RegistryKey k = root.CreateSubKey(subkey))
            {
                if (k != null) k.SetValue(valName, value, RegistryValueKind.DWord);
            }
        }

        public static void DeleteRegistryValue(string hive, string subkey, string valName, UninstallOptions opts)
        {
            if (opts.DryRun) return;

            if (!string.IsNullOrEmpty(opts.SandboxDir))
            {
                var sbState = LoadSandboxState(opts.SandboxDir);
                string fullKey = hive + "\\" + subkey;
                if (sbState["registry"] != null && sbState["registry"][fullKey] != null && sbState["registry"][fullKey]["values"] != null)
                {
                    if (sbState["registry"][fullKey]["values"].ContainsKey(valName))
                    {
                        sbState["registry"][fullKey]["values"].AsObject.Remove(valName);
                        SaveSandboxState(opts.SandboxDir, sbState);
                    }
                }
                return;
            }

            try
            {
                RegistryKey root = hive.ToUpper() == "HKLM" ? Registry.LocalMachine : Registry.CurrentUser;
                using (RegistryKey k = root.OpenSubKey(subkey, true))
                {
                    if (k != null) k.DeleteValue(valName, false);
                }
            }
            catch { }
        }

        public static bool QueryFirewallRuleExists(string ruleName, UninstallOptions opts)
        {
            if (!string.IsNullOrEmpty(opts.SandboxDir))
            {
                var sbState = LoadSandboxState(opts.SandboxDir);
                return sbState["firewall_rules"] != null && sbState["firewall_rules"].ContainsKey(ruleName);
            }

            try
            {
                using (RegistryKey k = Registry.LocalMachine.OpenSubKey(@"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\FirewallRules", false))
                {
                    if (k == null) return false;
                    string target = "|name=" + ruleName.ToLower() + "|";
                    foreach (string valName in k.GetValueNames())
                    {
                        object v = k.GetValue(valName);
                        if (v is string && ((string)v).ToLower().Contains(target))
                            return true;
                    }
                }
            }
            catch { }
            return false;
        }

        public static int ReadConfigPort(string dir, string key, int def)
        {
            try
            {
                string t = File.ReadAllText(Path.Combine(dir, "config.json"));
                var m = System.Text.RegularExpressions.Regex.Match(t, "\"" + key + "\"\\s*:\\s*(\\d+)");
                return m.Success ? int.Parse(m.Groups[1].Value) : def;
            }
            catch { return def; }
        }

        // Other PC Control installations: HKCU "Uninstall\PC Control*" InstallLocation and the default
        // installer folder; in the sandbox: folders listed in <sandbox>\other_installs.txt (tests).
        public static List<string> OtherInstallations(string baseDir, UninstallOptions opts)
        {
            var found = new List<string>();
            var candidates = new List<string>();
            if (!string.IsNullOrEmpty(opts.SandboxDir))
            {
                try
                {
                    string list = Path.Combine(opts.SandboxDir, "other_installs.txt");
                    if (File.Exists(list)) candidates.AddRange(File.ReadAllLines(list));
                }
                catch { }
            }
            else
            {
                try
                {
                    using (var k = Microsoft.Win32.Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Uninstall"))
                    {
                        if (k != null)
                        {
                            foreach (string name in k.GetSubKeyNames())
                            {
                                using (var sk = k.OpenSubKey(name))
                                {
                                    string dn = sk == null ? null : sk.GetValue("DisplayName") as string;
                                    string loc = sk == null ? null : sk.GetValue("InstallLocation") as string;
                                    if (dn != null && dn.StartsWith("PC Control", StringComparison.OrdinalIgnoreCase) && !string.IsNullOrEmpty(loc))
                                        candidates.Add(loc);
                                }
                            }
                        }
                    }
                }
                catch { }
                candidates.Add(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", "PC Control"));
            }
            foreach (string c in candidates)
            {
                string d = (c ?? "").Trim().Trim('"');
                if (d.Length == 0 || PathIsInside(d, baseDir, true) || !Directory.Exists(d)) continue;
                if (!File.Exists(Path.Combine(d, "server.py"))) continue;
                bool dup = false;
                foreach (string f in found) if (string.Equals(Path.GetFullPath(f).TrimEnd('\\'), Path.GetFullPath(d).TrimEnd('\\'), StringComparison.OrdinalIgnoreCase)) dup = true;
                if (!dup) found.Add(d);
            }
            return found;
        }

        public static string OtherInstallUsingPort(string baseDir, string key, int def, int port, UninstallOptions opts)
        {
            foreach (string d in OtherInstallations(baseDir, opts))
                if (ReadConfigPort(d, key, def) == port) return d;
            return null;
        }

        public static string SysExe(string rel)
        {
            string sys = Environment.GetFolderPath(Environment.SpecialFolder.System);
            if (!string.IsNullOrEmpty(sys))
            {
                string full = Path.Combine(sys, rel);
                if (File.Exists(full)) return full;
            }
            return rel;
        }

        private static bool IsAllowedFirewallRuleName(string ruleName)
        {
            if (string.IsNullOrWhiteSpace(ruleName)) return false;
            if (ruleName.IndexOf('"') >= 0 || ruleName.IndexOf('\r') >= 0 || ruleName.IndexOf('\n') >= 0) return false;
            if (ruleName.StartsWith("PC Control ", StringComparison.OrdinalIgnoreCase)) return true;
            return string.Equals(ruleName, "PC Control Server", StringComparison.OrdinalIgnoreCase)
                || string.Equals(ruleName, "PC Control WOL Relay", StringComparison.OrdinalIgnoreCase)
                || string.Equals(ruleName, "PC Control Server (TCP 5000)", StringComparison.OrdinalIgnoreCase)
                || string.Equals(ruleName, "PC Control Python", StringComparison.OrdinalIgnoreCase);
        }

        public static void DeleteFirewallRule(string ruleName, int port, UninstallOptions opts)
        {
            if (opts.DryRun) return;
            if (!IsAllowedFirewallRuleName(ruleName)) return;

            if (!string.IsNullOrEmpty(opts.SandboxDir))
            {
                var sbState = LoadSandboxState(opts.SandboxDir);
                if (sbState["firewall_rules"] != null && sbState["firewall_rules"].ContainsKey(ruleName))
                {
                    sbState["firewall_rules"].AsObject.Remove(ruleName);
                    SaveSandboxState(opts.SandboxDir, sbState);
                }
                return;
            }

            if (port < 1 || port > 65535) return;

            try
            {
                var psi = new ProcessStartInfo(SysExe("netsh.exe"), "advfirewall firewall delete rule name=\"" + ruleName + "\" protocol=TCP localport=" + port);
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                using (var p = Process.Start(psi))
                {
                    if (p != null) p.WaitForExit(5000);
                }
            }
            catch { }
        }
        #endregion

        #region Process Management
        public static List<int> StopOwnedProcesses(string baseDir, UninstallOptions opts, Action<string> log)
        {
            var stoppedPids = new List<int>();
            int currentPid = Process.GetCurrentProcess().Id;

            if (opts.DryRun)
            {
                log("[DRY-RUN] Process check: inspecting processes belonging to " + baseDir);
                return stoppedPids;
            }

            if (!string.IsNullOrEmpty(opts.SandboxDir))
            {
                log("[SANDBOX] Isolated mode: real system processes will not be killed.");
                return stoppedPids;
            }

            // Signal manual_stop so watchdog does not restart the server
            try
            {
                string logsDir = Path.Combine(baseDir, "logs");
                Directory.CreateDirectory(logsDir);
                File.WriteAllText(Path.Combine(logsDir, "manual_stop.flag"), "uninstall", Encoding.ASCII);
            }
            catch { }

            string normBase = baseDir.TrimEnd('\\', '/').ToLowerInvariant() + "\\";

            foreach (var proc in Process.GetProcesses())
            {
                if (proc.Id == currentPid) continue;
                bool isOwned = false;
                try
                {
                    string exePath = null;
                    try { exePath = proc.MainModule != null ? proc.MainModule.FileName : null; } catch { }

                    if (!string.IsNullOrEmpty(exePath))
                    {
                        string normExe = exePath.ToLowerInvariant();
                        if (normExe.StartsWith(normBase))
                        {
                            isOwned = true;
                        }
                    }

                    if (isOwned)
                    {
                        log("Stopping owned process: " + proc.ProcessName + " (PID " + proc.Id + ")");
                        try
                        {
                            proc.CloseMainWindow();
                            if (!proc.WaitForExit(2000))
                            {
                                proc.Kill();
                                proc.WaitForExit(3000);
                            }
                            stoppedPids.Add(proc.Id);
                        }
                        catch { }
                    }
                }
                catch { }
                finally
                {
                    try { proc.Dispose(); } catch { }
                }
            }

            return stoppedPids;
        }
        #endregion

        #region Plan Construction & Execution
        /// QA P-8: does this uninstall need administrator rights?
        public static bool NeedsElevation(UninstallOptions opts)
        {
            try
            {
                string baseDir = ResolveBaseDir(opts);
                if (!string.IsNullOrEmpty(baseDir) && Directory.Exists(baseDir))
                {
                    string probe = Path.Combine(baseDir, ".pcc-write-test-" + Guid.NewGuid().ToString("N").Substring(0, 8));
                    try { File.WriteAllText(probe, ""); File.Delete(probe); }
                    catch { return true; } // e.g. C:\\Program Files
                }
                if (!opts.RestoreSystemSettings) return false;
                string journalStatus, journalPath;
                var journal = LoadJournal(baseDir, opts, out journalStatus, out journalPath);
                var plan = BuildPlan(baseDir, journal, journalStatus, opts, msg => { });
                foreach (var item in plan)
                {
                    string a = item.PlannedAction ?? "NONE";
                    if (a != "NONE" && a != "KEEP_CONFLICT" && a != "DELETE_SHORTCUT") return true;
                }
                return HasProgramFirewallRules(baseDir);
            }
            catch { return true; }
        }

        static bool HasProgramFirewallRules(string baseDir)
        {
            string prefix = Path.GetFullPath(baseDir).TrimEnd('\\', '/').ToLowerInvariant() + "\\";
            using (RegistryKey k = Registry.LocalMachine.OpenSubKey(@"SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy\FirewallRules", false))
            {
                if (k == null) return false;
                foreach (string name in k.GetValueNames())
                {
                    string d = k.GetValue(name) as string;
                    if (d == null) continue;
                    foreach (string part in d.Split('|'))
                    {
                        if (!part.StartsWith("App=", StringComparison.OrdinalIgnoreCase)) continue;
                        if (Environment.ExpandEnvironmentVariables(part.Substring(4)).ToLowerInvariant().StartsWith(prefix)) return true;
                        break;
                    }
                }
            }
            return false;
        }

        public static List<ComponentPlan> BuildPlan(string baseDir, JsonValue journal, string journalStatus, UninstallOptions opts, Action<string> log)
        {
            var plan = new List<ComponentPlan>();

            if (journalStatus != "ok" || journal == null || journal["entries"] == null)
            {
                log("WARNING: System state journal is " + journalStatus + ". Applying safe fallback mode.");
                // Fallback for Firewall rules unambiguously created by PC Control
                string[] ownedRules = new string[] { "PC Control Server", "PC Control WOL Relay", "PC Control Server (TCP 5000)" };
                if (!string.IsNullOrEmpty(OtherInstallDir))
                {
                    log("Shared firewall rules kept: they belong to another PC Control installation at " + OtherInstallDir);
                    ownedRules = new string[0];
                }
                foreach (string rName in ownedRules)
                {
                    bool exists = QueryFirewallRuleExists(rName, opts);
                    if (exists)
                    {
                        plan.Add(new ComponentPlan
                        {
                            ComponentId = "firewall." + rName.Replace(" ", "_").ToLower(),
                            Category = "firewall",
                            Description = L10n.T("Правило брандмауэра Windows '", "Правило брандмауера Windows '", "Windows Firewall rule '") + rName + "'",
                            ExistedBefore = false,
                            OriginalValue = false,
                            AppliedValue = true,
                            CurrentValue = true,
                            HasConflict = false,
                            PlannedAction = "DELETE_RULE"
                        });
                    }
                }

                // Fallback for Startup shortcut
                string startupLnk;
                if (!string.IsNullOrEmpty(opts.SandboxDir))
                    startupLnk = Path.Combine(opts.SandboxDir, "startup", "PC_Control_Server.lnk");
                else
                    startupLnk = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Startup), "PC_Control_Server.lnk");

                if (File.Exists(startupLnk))
                {
                    plan.Add(new ComponentPlan
                    {
                        ComponentId = "shortcut.startup",
                        Category = "shortcut",
                        Description = L10n.T("Ярлык автозапуска PC_Control_Server.lnk", "Ярлик автозапуску PC_Control_Server.lnk", "Startup shortcut PC_Control_Server.lnk"),
                        ExistedBefore = false,
                        OriginalValue = false,
                        AppliedValue = true,
                        CurrentValue = true,
                        HasConflict = false,
                        PlannedAction = "DELETE_SHORTCUT"
                    });
                }
                return plan;
            }

            var entries = journal["entries"].AsObject;
            foreach (var kvp in entries)
            {
                string compId = kvp.Key;
                var entry = kvp.Value;
                string cat = entry["category"] != null ? entry["category"].AsString : "system";
                string desc = entry["description"] != null ? entry["description"].AsString : compId;
                var orig = entry["original_state"];
                var appl = entry["applied_state"];

                var item = new ComponentPlan
                {
                    ComponentId = compId,
                    Category = cat,
                    Description = desc
                };

                if (cat == "registry")
                {
                    string hive = orig["hive"] != null ? orig["hive"].AsString : "HKLM";
                    string subkey = orig["subkey"] != null ? orig["subkey"].AsString : "";
                    string valName = orig["value_name"] != null ? orig["value_name"].AsString : "";
                    bool origKeyExisted = orig["key_existed"] != null && orig["key_existed"].AsBool;
                    bool origValExisted = orig["value_existed"] != null && orig["value_existed"].AsBool;
                    int origVal = orig["value"] != null && orig["value"].Type == JsonValue.JsonType.Number ? orig["value"].AsInt : -1;
                    int applVal = appl["value"] != null && appl["value"].Type == JsonValue.JsonType.Number ? appl["value"].AsInt : -1;

                    item.ExistedBefore = origValExisted;
                    item.OriginalValue = origValExisted ? (object)origVal : null;
                    item.AppliedValue = applVal;

                    bool curKeyExisted, curValExisted;
                    int curVal;
                    QueryRegistryDword(hive, subkey, valName, opts, out curKeyExisted, out curValExisted, out curVal);
                    item.CurrentValue = curValExisted ? (object)curVal : null;

                    if (!curValExisted && !origValExisted)
                    {
                        item.PlannedAction = "NONE";
                    }
                    else if (curValExisted && origValExisted && curVal == origVal)
                    {
                        item.PlannedAction = "NONE";
                    }
                    else if (curValExisted && curVal == applVal)
                    {
                        // Clean rollback
                        item.PlannedAction = origValExisted ? "RESTORE_DWORD" : "DELETE_VALUE";
                    }
                    else
                    {
                        // Conflict! Current setting was changed to something other than applied and original
                        item.HasConflict = true;
                        if (opts.ConflictPolicy == ConflictResolutionPolicy.Keep)
                        {
                            item.PlannedAction = "KEEP_CONFLICT";
                        }
                        else
                        {
                            item.PlannedAction = origValExisted ? "RESTORE_DWORD" : "DELETE_VALUE";
                        }
                    }
                }
                else if (cat == "firewall")
                {
                    string ruleName = orig["rule_name"] != null ? orig["rule_name"].AsString : "PC Control Server";
                    bool origExisted = orig["existed"] != null && orig["existed"].AsBool;
                    bool curExisted = QueryFirewallRuleExists(ruleName, opts);

                    item.ExistedBefore = origExisted;
                    item.OriginalValue = origExisted;
                    item.AppliedValue = true;
                    item.CurrentValue = curExisted;

                    if (!curExisted)
                    {
                        item.PlannedAction = "NONE";
                    }
                    else if (!origExisted)
                    {
                        item.PlannedAction = "DELETE_RULE";
                    }
                    else
                    {
                        item.PlannedAction = "NONE"; // Preserves pre-existing rule
                    }
                }
                else if (cat == "shortcut")
                {
                    string scPath = orig["shortcut_path"] != null ? orig["shortcut_path"].AsString : "";
                    bool origExisted = orig["existed"] != null && orig["existed"].AsBool;
                    bool curExisted = File.Exists(scPath);

                    item.ExistedBefore = origExisted;
                    item.OriginalValue = origExisted;
                    item.AppliedValue = true;
                    item.CurrentValue = curExisted;

                    if (curExisted && !origExisted)
                    {
                        item.PlannedAction = "DELETE_SHORTCUT";
                    }
                    else
                    {
                        item.PlannedAction = "NONE";
                    }
                }
                else if (cat == "wol_adapter")
                {
                    string nicName = orig["adapter_name"] != null ? orig["adapter_name"].AsString : "";
                    string nicDesc = orig["interface_description"] != null ? orig["interface_description"].AsString : "";
                    string origMagic = orig["wake_on_magic_packet"] != null ? orig["wake_on_magic_packet"].AsString : "0";
                    string origPattern = orig["wake_on_pattern"] != null ? orig["wake_on_pattern"].AsString : "0";
                    bool origArmed = orig["wake_armed"] != null && orig["wake_armed"].AsBool;

                    item.ExistedBefore = true;
                    item.OriginalValue = string.Format("Magic:{0}, Pattern:{1}, Armed:{2}", origMagic, origPattern, origArmed);
                    item.AppliedValue = "Magic:1, Pattern:1, Armed:True";
                    item.CurrentValue = "Active";

                    item.PlannedAction = "RESTORE_WOL_ADAPTER";
                }

                plan.Add(item);
            }

            return plan;
        }

        public static void ExecutePlan(List<ComponentPlan> plan, JsonValue journal, string baseDir, UninstallOptions opts, Action<string> log)
        {
            foreach (var item in plan)
            {
                if (item.PlannedAction == "NONE")
                {
                    item.ExecutionResult = "UNCHANGED";
                    log("Component [" + item.ComponentId + "] left unchanged.");
                    continue;
                }

                if (item.PlannedAction == "KEEP_CONFLICT")
                {
                    item.ExecutionResult = "CONFLICT_KEPT";
                    log("CONFLICT DETECTED for [" + item.ComponentId + "]! User modified setting after install. Kept unchanged per safety policy.");
                    continue;
                }

                if (item.Category == "registry" && opts.RestoreSystemSettings)
                {
                    var orig = journal != null && journal["entries"] != null && journal["entries"][item.ComponentId] != null
                        ? journal["entries"][item.ComponentId]["original_state"] : null;
                    string hive = orig != null && orig["hive"] != null ? orig["hive"].AsString : "HKLM";
                    string subkey = orig != null && orig["subkey"] != null ? orig["subkey"].AsString : "";
                    string valName = orig != null && orig["value_name"] != null ? orig["value_name"].AsString : "";

                    if (item.PlannedAction == "RESTORE_DWORD" && orig != null)
                    {
                        int origVal = orig["value"].AsInt;
                        log("Restoring registry [" + hive + "\\" + subkey + "\\" + valName + "] to original value: " + origVal);
                        SetRegistryDword(hive, subkey, valName, origVal, opts);
                        item.ExecutionResult = item.HasConflict ? "CONFLICT_RESTORED" : "RESTORED";
                    }
                    else if (item.PlannedAction == "DELETE_VALUE")
                    {
                        log("Removing registry value [" + hive + "\\" + subkey + "\\" + valName + "] created by application.");
                        DeleteRegistryValue(hive, subkey, valName, opts);
                        item.ExecutionResult = item.HasConflict ? "CONFLICT_RESTORED" : "RESTORED";
                    }
                }
                else if (item.Category == "firewall" && opts.RestoreSystemSettings)
                {
                    string ruleName = "PC Control Server";
                    if (journal != null && journal["entries"] != null && journal["entries"][item.ComponentId] != null)
                    {
                        var orig = journal["entries"][item.ComponentId]["original_state"];
                        if (orig != null && orig["rule_name"] != null) ruleName = orig["rule_name"].AsString;
                    }
                    else if (item.ComponentId.Contains("wol_relay")) ruleName = "PC Control WOL Relay";

                    // QA L-4: other PC Control installations use the same rule names. Delete only this
                    // installation's port, and keep the rule when another installation uses the same port.
                    bool relay = ruleName.IndexOf("WOL", StringComparison.OrdinalIgnoreCase) >= 0;
                    int port = ReadConfigPort(baseDir, relay ? "relay_port" : "port", relay ? 5050 : 5000);
                    string other = OtherInstallUsingPort(baseDir, relay ? "relay_port" : "port", relay ? 5050 : 5000, port, opts);
                    if (other != null)
                    {
                        log("Firewall rule '" + ruleName + "' (port " + port + ") is also used by " + other + " - kept.");
                        item.ExecutionResult = "RULE_KEPT_SHARED";
                    }
                    else
                    {
                        log("Deleting firewall rule: " + ruleName + " (TCP " + port + ")");
                        DeleteFirewallRule(ruleName, port, opts);
                        item.ExecutionResult = "RULE_REMOVED";
                    }
                }
                else if (item.Category == "shortcut" && opts.RemoveShortcuts)
                {
                    string scPath = null;
                    if (journal != null && journal["entries"] != null && journal["entries"][item.ComponentId] != null)
                    {
                        var orig = journal["entries"][item.ComponentId]["original_state"];
                        if (orig != null && orig["shortcut_path"] != null) scPath = orig["shortcut_path"].AsString;
                    }
                    if (string.IsNullOrEmpty(scPath))
                    {
                        if (!string.IsNullOrEmpty(opts.SandboxDir))
                            scPath = Path.Combine(opts.SandboxDir, "startup", "PC_Control_Server.lnk");
                        else
                            scPath = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Startup), "PC_Control_Server.lnk");
                    }

                    // QA L-5: the Startup shortcut has a shared name - remove it only if it starts THIS installation
                    // (the sandbox applies the same check: its fake .lnk files contain the target as text)
                    bool ownShortcut = !File.Exists(scPath)
                        || PathIsInside(ReadShortcutTarget(scPath), baseDir, false)
                        || ShortcutArgsInside(scPath, baseDir)
                        || (!string.IsNullOrEmpty(opts.SandboxDir) && SandboxShortcutPointsInside(scPath, baseDir));
                    if (File.Exists(scPath) && !ownShortcut)
                    {
                        log("Startup shortcut belongs to another PC Control installation - kept: " + scPath);
                    }
                    else if (File.Exists(scPath))
                    {
                        log("Removing shortcut: " + scPath);
                        if (!opts.DryRun)
                        {
                            try { File.Delete(scPath); } catch (Exception ex) { log("Shortcut delete warning: " + ex.Message); }
                        }
                    }
                    item.ExecutionResult = "SHORTCUT_REMOVED";
                }
                else if (item.PlannedAction == "RESTORE_WOL_ADAPTER" && opts.RestoreSystemSettings)
                {
                    var entry = journal != null && journal["entries"] != null && journal["entries"][item.ComponentId] != null
                        ? journal["entries"][item.ComponentId] : null;
                    if (entry != null && entry["original_state"] != null)
                    {
                        var orig = entry["original_state"];
                        string nicName = orig["adapter_name"] != null ? orig["adapter_name"].AsString : "";
                        string nicDesc = orig["interface_description"] != null ? orig["interface_description"].AsString : "";
                        string origMagic = orig["wake_on_magic_packet"] != null ? orig["wake_on_magic_packet"].AsString : "0";
                        string origPattern = orig["wake_on_pattern"] != null ? orig["wake_on_pattern"].AsString : "0";
                        bool origArmed = orig["wake_armed"] != null && orig["wake_armed"].AsBool;

                        log("Restoring network adapter WOL settings for: " + nicName);
                        RestoreWolAdapter(nicName, nicDesc, origMagic, origPattern, origArmed, opts, log);
                        item.ExecutionResult = "ADAPTER_RESTORED";
                    }
                }
            }
        }

        public static void RunPowerShell(string script)
        {
            RunPowerShellEncoded(script, null);
        }

        private static void RunPowerShellEncoded(string script, Dictionary<string, string> envVars)
        {
            try
            {
                string encoded = Convert.ToBase64String(Encoding.Unicode.GetBytes(script));
                var psi = new ProcessStartInfo(
                    SysExe(@"WindowsPowerShell\v1.0\powershell.exe"),
                    "-NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand " + encoded)
                {
                    CreateNoWindow = true,
                    UseShellExecute = false,
                    WindowStyle = ProcessWindowStyle.Hidden
                };
                if (envVars != null)
                {
                    foreach (var kvp in envVars)
                    {
                        psi.EnvironmentVariables[kvp.Key] = kvp.Value ?? "";
                    }
                }
                using (var p = Process.Start(psi))
                {
                    if (p != null) p.WaitForExit(10000);
                }
            }
            catch { }
        }

        public static void RestoreWolAdapter(string nicName, string nicDesc, string origMagic, string origPattern, bool origArmed, UninstallOptions opts, Action<string> log)
        {
            if (opts.DryRun)
            {
                log(string.Format("[DRY-RUN] Restore adapter '{0}': WakeOnMagicPacket={1}, WakeOnPattern={2}, WakeArmed={3}", nicName, origMagic, origPattern, origArmed));
                return;
            }

            if (!string.IsNullOrEmpty(opts.SandboxDir))
            {
                string mockFile = Path.Combine(opts.SandboxDir, "mock_windows_state.json");
                try
                {
                    if (File.Exists(mockFile))
                    {
                        var state = JsonValue.Parse(File.ReadAllText(mockFile, Encoding.UTF8));
                        if (state != null && state["wol_adapters"] != null)
                        {
                            var adapters = state["wol_adapters"].AsObject;
                            if (adapters.ContainsKey(nicName))
                            {
                                adapters[nicName]["WakeOnMagicPacket"] = JsonValue.From(origMagic);
                                adapters[nicName]["WakeOnPattern"] = JsonValue.From(origPattern);
                                adapters[nicName]["wake_armed"] = JsonValue.From(origArmed);
                                File.WriteAllText(mockFile, state.ToString(), new UTF8Encoding(false));
                            }
                        }
                    }
                }
                catch { }
                log(string.Format("Restored sandbox WOL adapter '{0}' to original state.", nicName));
                return;
            }

            try
            {
                var digitsOnly = new System.Text.RegularExpressions.Regex("^[0-9]+$");
                if (!string.IsNullOrEmpty(nicName) && !string.IsNullOrEmpty(origMagic) && origMagic != "1" && digitsOnly.IsMatch(origMagic))
                {
                    RunPowerShellEncoded(
                        "Set-NetAdapterAdvancedProperty -Name $env:PCC_NIC -RegistryKeyword '*WakeOnMagicPacket' -RegistryValue $env:PCC_VAL -ErrorAction SilentlyContinue",
                        new Dictionary<string, string> { { "PCC_NIC", nicName }, { "PCC_VAL", origMagic } });
                }
                if (!string.IsNullOrEmpty(nicName) && !string.IsNullOrEmpty(origPattern) && origPattern != "1" && digitsOnly.IsMatch(origPattern))
                {
                    RunPowerShellEncoded(
                        "Set-NetAdapterAdvancedProperty -Name $env:PCC_NIC -RegistryKeyword '*WakeOnPattern' -RegistryValue $env:PCC_VAL -ErrorAction SilentlyContinue",
                        new Dictionary<string, string> { { "PCC_NIC", nicName }, { "PCC_VAL", origPattern } });
                }
                if (!origArmed && !string.IsNullOrEmpty(nicDesc))
                {
                    string cleanDesc = nicDesc.Replace("\"", "").Replace("\r", "").Replace("\n", "").Replace("\0", "").Trim();
                    if (!string.IsNullOrEmpty(cleanDesc))
                    {
                        var psi = new ProcessStartInfo(SysExe("powercfg.exe"), "/devicedisablewake \"" + cleanDesc + "\"")
                        {
                            CreateNoWindow = true,
                            UseShellExecute = false,
                            WindowStyle = ProcessWindowStyle.Hidden
                        };
                        using (var p = Process.Start(psi))
                        {
                            if (p != null) p.WaitForExit(5000);
                        }
                    }
                }
                log(string.Format("Restored network adapter '{0}' Wake-on-LAN and powercfg settings.", nicName));
            }
            catch (Exception ex)
            {
                log("Warning restoring network adapter: " + ex.Message);
            }
        }

        public static void CleanAppDataAndFiles(string baseDir, UninstallOptions opts, Action<string> log)
        {
            if (opts.DryRun)
            {
                log("[DRY-RUN] Directory cleanup: would clean local app cache and project directory files.");
                return;
            }

            // 1. Clean LocalAppData
            if (opts.CleanLocalAppCache)
            {
                string localApp;
                if (!string.IsNullOrEmpty(opts.SandboxDir))
                    localApp = Path.Combine(opts.SandboxDir, "localappdata", "PCControl");
                else
                    localApp = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "PCControl");

                if (Directory.Exists(localApp) && !string.IsNullOrEmpty(OtherInstallDir) && string.IsNullOrEmpty(opts.SandboxDir))
                {
                    log("Shared cache " + localApp + " kept: another PC Control installation uses it (" + OtherInstallDir + ")");
                }
                else if (Directory.Exists(localApp))
                {
                    log("Cleaning local cache (state journal, portable Android SDK) in: " + localApp);
                    if (!DeleteTree(localApp)) log("Warning: could not completely clean " + localApp);
                }
                // Запасное место Android SDK, когда путь профиля содержит кириллицу/пробелы (build_apk.py)
                if (string.IsNullOrEmpty(opts.SandboxDir) && string.IsNullOrEmpty(OtherInstallDir))
                {
                    string progData = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData), "PCControl");
                    if (Directory.Exists(progData))
                    {
                        log("Cleaning shared Android SDK cache in: " + progData);
                        if (!DeleteTree(progData)) log("Warning: could not completely clean " + progData);
                    }
                }
            }

            // 2. Clean mock registration if in sandbox mode
            if (!string.IsNullOrEmpty(opts.SandboxDir))
            {
                string mockReg = Path.Combine(opts.SandboxDir, "mock_uninstall_reg.json");
                if (File.Exists(mockReg)) { try { File.Delete(mockReg); } catch { } }

                // Если baseDir не находится внутри песочницы (например, запуск Uninstall.exe из каталога репозитория для юнит-тестов),
                // не производим удаление файлов рабочего каталога репозитория!
                string fullBase = Path.GetFullPath(baseDir).TrimEnd('\\', '/');
                string fullSandbox = Path.GetFullPath(opts.SandboxDir).TrimEnd('\\', '/');
                if (!fullBase.StartsWith(fullSandbox, StringComparison.OrdinalIgnoreCase))
                {
                    log("Sandbox mode: baseDir is outside sandbox directory, skipping application files deletion.");
                    return;
                }
            }
            else
            {
                // Регистрация в «Программы и компоненты» и папка в меню «Пуск» — общие по имени
                // «PC Control». Удаляются, только если указывают на ЭТУ установку: раньше удаление
                // одной копии убирало регистрацию и ярлыки другой.
                string uninstSubkey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\PC Control";
                foreach (RegistryKey hive in new RegistryKey[] { Registry.CurrentUser, Registry.LocalMachine })
                {
                    try
                    {
                        string loc = null;
                        using (RegistryKey k = hive.OpenSubKey(uninstSubkey, false))
                        {
                            if (k == null) continue;
                            loc = k.GetValue("InstallLocation") as string;
                        }
                        if (PathIsInside(loc, baseDir, true))
                        {
                            hive.DeleteSubKeyTree(uninstSubkey, false);
                            log("Removed Windows Apps registration (" + hive.Name + ").");
                        }
                        else
                        {
                            log("Apps registration kept: it belongs to another installation (" + loc + ").");
                        }
                    }
                    catch { }
                }

                try
                {
                    string startMenu = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "PC Control");
                    string lnk = Path.Combine(startMenu, "PC Control.lnk");
                    if (Directory.Exists(startMenu))
                    {
                        string target = File.Exists(lnk) ? ReadShortcutTarget(lnk) : null;
                        if (target == null || PathIsInside(target, baseDir, false))
                        {
                            DeleteTree(startMenu);
                            log("Removed Start menu folder: " + startMenu);
                        }
                        else
                        {
                            log("Start menu shortcuts kept: they belong to another installation (" + target + ").");
                        }
                    }
                }
                catch { }
            }

            if (string.IsNullOrEmpty(baseDir) || !Directory.Exists(baseDir))
            {
                return;
            }

            log("Cleaning application directory files in " + baseDir);
            string selfExe = Process.GetCurrentProcess().MainModule.FileName;
            string manifestPath = Path.Combine(baseDir, "install_manifest.json");

            // Проверяем наличие install_manifest.json
            bool manifestHandled = false;
            if (File.Exists(manifestPath))
            {
                try
                {
                    string json = File.ReadAllText(manifestPath, Encoding.UTF8);
                    var manifest = JsonValue.Parse(json);
                    if (manifest != null && manifest["files"] != null && manifest["files"].AsList != null)
                    {
                        log("Using verified installation manifest to safely delete only installed files.");
                        var filesList = manifest["files"].AsList;
                        var dirSet = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

                        foreach (var fItem in filesList)
                        {
                            if (fItem == null) continue;
                            string rel = fItem["path"] != null ? fItem["path"].AsString : null;
                            if (string.IsNullOrWhiteSpace(rel)) continue;

                            // QA R-15: an absolute path or ".." in the manifest must never reach outside
                            // the program folder.
                            string fullPath;
                            try { fullPath = Path.GetFullPath(Path.Combine(baseDir, rel.Replace('/', '\\'))); }
                            catch { log("Skipped invalid manifest path: " + rel); continue; }
                            string baseRoot = Path.GetFullPath(baseDir).TrimEnd('\\', '/') + "\\";
                            if (Path.IsPathRooted(rel) || !fullPath.StartsWith(baseRoot, StringComparison.OrdinalIgnoreCase))
                            {
                                log("Skipped manifest path outside the program folder: " + rel);
                                continue;
                            }

                            // Защита пользовательских данных
                            if (opts.KeepUserData)
                            {
                                string fName = Path.GetFileName(fullPath);
                                if (fName.Equals("config.json", StringComparison.OrdinalIgnoreCase) ||
                                    fName.Equals("launch_presets.json", StringComparison.OrdinalIgnoreCase) ||
                                    rel.StartsWith("logs", StringComparison.OrdinalIgnoreCase) ||
                                    rel.StartsWith("backups", StringComparison.OrdinalIgnoreCase) ||
                                    fName.EndsWith(".user.json", StringComparison.OrdinalIgnoreCase))
                                {
                                    log("Preserved user configuration: " + rel);
                                    continue;
                                }
                            }

                            if (string.Equals(fullPath, selfExe, StringComparison.OrdinalIgnoreCase))
                                continue;

                            if (File.Exists(fullPath))
                            {
                                try
                                {
                                    File.Delete(fullPath);
                                    string dir = Path.GetDirectoryName(fullPath);
                                    if (!string.Equals(dir, baseDir, StringComparison.OrdinalIgnoreCase))
                                        dirSet.Add(dir);
                                }
                                catch { }
                            }
                        }

                        // Удаляем директории проекта снизу вверх ТОЛЬКО если они пусты
                        var dirsSorted = new List<string>(dirSet);
                        dirsSorted.Sort((a, b) => b.Length.CompareTo(a.Length));
                        foreach (string d in dirsSorted)
                        {
                            try
                            {
                                if (Directory.Exists(d) && Directory.GetFileSystemEntries(d).Length == 0)
                                {
                                    Directory.Delete(d, false); // Без рекурсии!
                                }
                            }
                            catch { }
                        }

                        // Удаляем сам манифест
                        try { File.Delete(manifestPath); } catch { }
                        manifestHandled = true;
                    }
                }
                catch (Exception ex)
                {
                    log("Manifest parsing warning: " + ex.Message + ". Falling back to strict whitelist safety cleanup.");
                }
            }

            if (!manifestHandled)
            {
                log("No installation manifest (ZIP install): removing the known PC Control files and folders; foreign files are preserved.");
            }
            // Всегда, и после удаления по манифесту тоже: манифест перечисляет только файлы,
            // распакованные установщиком, а программа сама создаёт runtime\, logs\, Android SDK,
            // __pycache__, config.json, файлы обновлений... Раньше всё это оставалось, папка не
            // удалялась, и пользователь видел «удалилось не всё».
            RemoveOwnedItems(baseDir, selfExe, opts, log);
            RemoveFinishedUpdateWorkspaces(baseDir, opts, log);

            // Попытка удалить корневую директорию ТОЛЬКО ЕСЛИ ОНА ПОЛНОСТЬЮ ПУСТА
            try
            {
                if (Directory.Exists(baseDir) && Directory.GetFileSystemEntries(baseDir).Length == 0)
                {
                    Directory.Delete(baseDir, false);
                }
            }
            catch { }
        }

        // Файлы, которые лежат в корне папки PC Control: из релиза, из ZIP GitHub и созданные программой.
        private static readonly string[] OwnedRootFiles = new string[]
        {
            "Launcher.exe", "Uninstall.exe", "unstaller.exe", "PC-Control-Setup.exe", "server.py", "open_app.pyw",
            "pc_control.ico", "requirements.txt", "requirements-runtime.lock", "runtime-source.json",
            "config.example.json", "README.md", "README.ru.md", "LICENSE", "LICENSE-THIRD-PARTY.md", "START_HERE.txt",
            "launcher.bat", "start_server.bat", "stop_server.bat", "change_password.bat", "uninstall.bat",
            "release-manifest.json", "install_manifest.json", "PC_Control.apk", "PC-Control.apk", "PC_Control.apk.idsig",
            "watchdog.pyw", "version.json", "build-info.json", ".gitattributes", ".gitignore",
            "error_log.txt", "setup_autologon.log",
            ".pccontrol-update.pending", ".pccontrol-update.pending.invalid", ".pccontrol-update.pending.attempts", "PC Control.lnk", "tailscale-setup-1.102.4.exe"
        };
        // Пользовательские данные: остаются, если отмечено «Сохранить пользовательские настройки»
        private static readonly string[] UserDataRootFiles = new string[] { "config.json", "launch_presets.json", "actions_log.jsonl", "listening_history.json" };
        // Папки программы (удаляются целиком: внутри только файлы PC Control и то, что она сама создала).
        private static readonly string[] OwnedDirs = new string[]
        {
            "web", "core", "modules", "scripts", "android_app", "tools", "runtime", "streamer_rs", "tests", "docs",
            "chrome_extension", "media_helper_rs",
            ".android_sdk", "__pycache__", "venv"
        };

        public static void RemoveOwnedItems(string baseDir, string selfExe, UninstallOptions opts, Action<string> log)
        {
            var files = new List<string>(OwnedRootFiles);
            if (!opts.KeepUserData) files.AddRange(UserDataRootFiles);
            foreach (string fName in files)
            {
                string fPath = Path.Combine(baseDir, fName);
                if (string.Equals(fPath, selfExe, StringComparison.OrdinalIgnoreCase)) continue;
                if (File.Exists(fPath))
                {
                    try { File.SetAttributes(fPath, FileAttributes.Normal); File.Delete(fPath); }
                    catch (Exception ex) { log("Could not delete " + fName + ": " + ex.Message); }
                }
            }
            // Временные файлы рядом с config.json (атомарная запись) и *.log в корне
            foreach (string pattern in new string[] { "config-*.tmp", "*.log" })
            {
                try
                {
                    foreach (string f in Directory.GetFiles(baseDir, pattern, SearchOption.TopDirectoryOnly))
                    {
                        try { File.Delete(f); } catch { }
                    }
                }
                catch { }
            }

            var dirs = new List<string>(OwnedDirs);
            if (!opts.KeepUserData) { dirs.Add("logs"); dirs.Add("screenshots"); }
            try
            {
                foreach (string d in Directory.GetDirectories(baseDir, ".runtime-setup-*", SearchOption.TopDirectoryOnly))
                    dirs.Add(Path.GetFileName(d));
            }
            catch { }
            foreach (string sub in dirs)
            {
                string subPath = Path.Combine(baseDir, sub);
                if (Directory.Exists(subPath) && !DeleteTree(subPath))
                {
                    log("Could not completely delete folder: " + subPath + " (a file is in use or access is denied)");
                }
            }
        }

        // Удаляет папку целиком, снимая «только чтение» (JDK/SDK содержат такие файлы — из-за них
        // Directory.Delete(path, true) падал и папка оставалась).
        public static bool DeleteTree(string path)
        {
            for (int attempt = 0; attempt < 3; attempt++)
            {
                try
                {
                    if (!Directory.Exists(path)) return true;
                    foreach (string f in Directory.GetFiles(path, "*", SearchOption.AllDirectories))
                    {
                        try { File.SetAttributes(f, FileAttributes.Normal); } catch { }
                    }
                    Directory.Delete(path, true);
                    return true;
                }
                catch
                {
                    // QA P-7: files deeper than 260 characters (runtime\...\__pycache__) make the .NET
                    // calls fail - delete with \\?\ paths instead.
                    try { if (DeleteTreeLong(path)) return true; } catch { }
                    Thread.Sleep(700);
                }
            }
            return !Directory.Exists(path);
        }

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern IntPtr FindFirstFileW(string name, out WIN32_FIND_DATAW data);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool FindNextFileW(IntPtr h, out WIN32_FIND_DATAW data);
        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool FindClose(IntPtr h);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool DeleteFileW(string name);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool RemoveDirectoryW(string name);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool SetFileAttributesW(string name, uint attrs);

        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        struct WIN32_FIND_DATAW
        {
            public uint dwFileAttributes;
            public System.Runtime.InteropServices.ComTypes.FILETIME ftCreationTime, ftLastAccessTime, ftLastWriteTime;
            public uint nFileSizeHigh, nFileSizeLow, dwReserved0, dwReserved1;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] public string cFileName;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 14)] public string cAlternateFileName;
        }

        static string LongPath(string path)
        {
            string full = Path.GetFullPath(path).TrimEnd('\\');
            if (full.StartsWith(@"\\?\")) return full;
            if (full.StartsWith(@"\\")) return @"\\?\UNC\" + full.Substring(2);
            return @"\\?\" + full;
        }

        /// Recursive delete with \\?\ paths (no MAX_PATH limit); reparse points are removed, not followed.
        public static bool DeleteTreeLong(string path)
        {
            return DeleteTreeLongInner(LongPath(path));
        }

        static bool DeleteTreeLongInner(string dir)
        {
            WIN32_FIND_DATAW fd;
            IntPtr h = FindFirstFileW(dir + "\\*", out fd);
            if (h != new IntPtr(-1))
            {
                try
                {
                    do
                    {
                        if (fd.cFileName == "." || fd.cFileName == "..") continue;
                        string child = dir + "\\" + fd.cFileName;
                        bool isDir = (fd.dwFileAttributes & 0x10) != 0;
                        bool isLink = (fd.dwFileAttributes & 0x400) != 0;
                        SetFileAttributesW(child, 0x80); // FILE_ATTRIBUTE_NORMAL (read-only JDK files)
                        if (isDir && !isLink) DeleteTreeLongInner(child);
                        else if (isDir) RemoveDirectoryW(child);
                        else DeleteFileW(child);
                    } while (FindNextFileW(h, out fd));
                }
                finally { FindClose(h); }
            }
            SetFileAttributesW(dir, 0x10);
            return RemoveDirectoryW(dir);
        }

        // Завершённые рабочие папки обновлений (.pccontrol-update-*) рядом с папкой программы,
        // которые принадлежат именно этой установке (finished.json → base).
        public static void RemoveFinishedUpdateWorkspaces(string baseDir, UninstallOptions opts, Action<string> log)
        {
            try
            {
                string parent = Path.GetDirectoryName(Path.GetFullPath(baseDir).TrimEnd('\\', '/'));
                if (string.IsNullOrEmpty(parent) || !Directory.Exists(parent)) return;
                string normBase = Path.GetFullPath(baseDir).TrimEnd('\\', '/');
                foreach (string job in Directory.GetDirectories(parent, ".pccontrol-update-*", SearchOption.TopDirectoryOnly))
                {
                    string finished = Path.Combine(job, "finished.json");
                    if (!File.Exists(finished)) continue;
                    try
                    {
                        var fin = JsonValue.Parse(File.ReadAllText(finished, Encoding.UTF8));
                        string jb = fin != null && fin["base"] != null ? fin["base"].AsString : null;
                        if (!string.IsNullOrEmpty(jb) && string.Equals(Path.GetFullPath(jb).TrimEnd('\\', '/'), normBase, StringComparison.OrdinalIgnoreCase))
                        {
                            log("Removing finished update workspace: " + job);
                            DeleteTree(job);
                        }
                    }
                    catch { }
                }
            }
            catch { }
        }

        // Что осталось в папке после удаления (чужие файлы пользователя) — показываем в итоге.
        public static List<string> ListRemainingEntries(string baseDir)
        {
            var left = new List<string>();
            try
            {
                if (!Directory.Exists(baseDir)) return left;
                string selfExe = Process.GetCurrentProcess().MainModule.FileName;
                foreach (string e in Directory.GetFileSystemEntries(baseDir))
                {
                    if (string.Equals(e, selfExe, StringComparison.OrdinalIgnoreCase)) continue;
                    left.Add(Path.GetFileName(e));
                }
            }
            catch { }
            return left;
        }

        // Входящие правила брандмауэра, которые Windows сама создала для программ из папки PC Control
        // (runtime\pythonw.exe и т.п., в том числе блокирующие), и наше правило «PC Control Python».
        // Раньше они оставались в системе после удаления.
        public static void RemoveProgramFirewallRules(string baseDir, UninstallOptions opts, Action<string> log)
        {
            if (opts.DryRun)
            {
                log("[DRY-RUN] Would remove Windows Firewall rules bound to programs in " + baseDir);
                return;
            }
            if (!string.IsNullOrEmpty(opts.SandboxDir)) return;
            string prefix = Path.GetFullPath(baseDir).TrimEnd('\\', '/').ToLowerInvariant() + "\\";
            string script =
                "$p = $env:PCC_PREFIX;" +
                "$k = Get-Item -LiteralPath 'HKLM:\\SYSTEM\\CurrentControlSet\\Services\\SharedAccess\\Parameters\\FirewallPolicy\\FirewallRules';" +
                "$n = 0; foreach ($id in $k.GetValueNames()) { $d = [string]$k.GetValue($id);" +
                " foreach ($part in $d.Split('|')) { if ($part.StartsWith('App=', [StringComparison]::OrdinalIgnoreCase)) {" +
                "  $a = [Environment]::ExpandEnvironmentVariables($part.Substring(4)).ToLowerInvariant();" +
                "  if ($a.StartsWith($p) -and ($a.Substring($p.Length) -match '^(runtime\\\\|tools\\\\)?[^\\\\]+\\.exe$')) { try { Remove-NetFirewallRule -Name $id -ErrorAction Stop; $n++ } catch {} }; break } } };" +
                // QA L-4: no delete by NAME - «PC Control Python» rules of other installations share the name;
                // ours are bound to runtime\python(w).exe inside this folder and are removed by the loop above.
                "Write-Output $n";
            try
            {
                string encoded = Convert.ToBase64String(Encoding.Unicode.GetBytes(script));
                var psi = new ProcessStartInfo(SysExe(@"WindowsPowerShell\v1.0\powershell.exe"), "-NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand " + encoded)
                {
                    CreateNoWindow = true,
                    UseShellExecute = false,
                    RedirectStandardOutput = true,
                    WindowStyle = ProcessWindowStyle.Hidden
                };
                psi.EnvironmentVariables["PCC_PREFIX"] = prefix;
                using (var p = Process.Start(psi))
                {
                    string output = p.StandardOutput.ReadToEnd();
                    p.WaitForExit(30000);
                    log("Removed Windows Firewall rules bound to PC Control programs: " + output.Trim());
                }
            }
            catch (Exception ex)
            {
                log("Warning removing program firewall rules: " + ex.Message);
            }
        }

        // Ярлык «PC Control.lnk» на рабочем столе (создаёт установщик и open_app.pyw --create-shortcut) —
        // удаляется, только если он указывает внутрь папки программы.
        public static void RemoveDesktopShortcut(string baseDir, UninstallOptions opts, Action<string> log)
        {
            if (opts.DryRun || !string.IsNullOrEmpty(opts.SandboxDir) || !opts.RemoveShortcuts) return;
            string prefix = Path.GetFullPath(baseDir).TrimEnd('\\', '/') + "\\";
            foreach (var folder in new Environment.SpecialFolder[] { Environment.SpecialFolder.DesktopDirectory, Environment.SpecialFolder.CommonDesktopDirectory })
            {
                try
                {
                    string lnk = Path.Combine(Environment.GetFolderPath(folder), "PC Control.lnk");
                    if (!File.Exists(lnk)) continue;
                    string target = ReadShortcutTarget(lnk);
                    if (PathIsInside(target, baseDir, false))
                    {
                        File.Delete(lnk);
                        log("Removed desktop shortcut: " + lnk);
                    }
                }
                catch (Exception ex) { log("Desktop shortcut warning: " + ex.Message); }
            }
        }

        // path == dir (allowSame) или path внутри dir
        public static bool PathIsInside(string path, string dir, bool allowSame)
        {
            if (string.IsNullOrEmpty(path) || string.IsNullOrEmpty(dir)) return false;
            try
            {
                string p = Path.GetFullPath(path.Trim().Trim('"')).TrimEnd('\\', '/');
                string d = Path.GetFullPath(dir).TrimEnd('\\', '/');
                if (allowSame && string.Equals(p, d, StringComparison.OrdinalIgnoreCase)) return true;
                return p.StartsWith(d + "\\", StringComparison.OrdinalIgnoreCase);
            }
            catch { return false; }
        }

        private static bool SandboxShortcutPointsInside(string lnkPath, string baseDir)
        {
            try
            {
                string d = Path.GetFullPath(baseDir).TrimEnd('\\', '/') + "\\";
                return File.ReadAllText(lnkPath).IndexOf(d, StringComparison.OrdinalIgnoreCase) >= 0;
            }
            catch { return false; }
        }

        // wscript.exe start_silent.vbs / pythonw.exe <script>: the installation folder is in the arguments
        private static bool ShortcutArgsInside(string lnkPath, string baseDir)
        {
            try
            {
                Type t = Type.GetTypeFromProgID("WScript.Shell");
                object shell = Activator.CreateInstance(t);
                object sc = t.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[] { lnkPath });
                string args = (string)sc.GetType().InvokeMember("Arguments", BindingFlags.GetProperty, null, sc, null) ?? "";
                string d = Path.GetFullPath(baseDir).TrimEnd('\\', '/') + "\\";
                return args.IndexOf(d, StringComparison.OrdinalIgnoreCase) >= 0;
            }
            catch { return false; }
        }

        private static string ReadShortcutTarget(string lnkPath)
        {
            try
            {
                Type shellType = Type.GetTypeFromProgID("WScript.Shell");
                object shell = Activator.CreateInstance(shellType);
                object sc = shellType.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[] { lnkPath });
                return (string)sc.GetType().InvokeMember("TargetPath", BindingFlags.GetProperty, null, sc, null);
            }
            catch { return null; }
        }

        public static void ScheduleSelfDeletion(string baseDir, UninstallOptions opts, Action<string> log)
        {
            if (opts.DryRun || opts.NoSelfDelete || !string.IsNullOrEmpty(opts.SandboxDir))
            {
                log("Self deletion skipped (dry-run, no-self-delete or sandbox mode active).");
                return;
            }

            try
            {
                string selfExe = Process.GetCurrentProcess().MainModule.FileName;
                // ВНИМАНИЕ: rmdir вызывается БЕЗ /s /q, чтобы исключить удаление непустой папки с чужими файлами!
                // Пути передаются через переменные окружения + /v:on, чтобы спецсимволы (& | ^ % ') не могли выполнить инъекцию.
                string cmdArgs = "/d /s /v:on /c \"\"!PCC_PING!\" 127.0.0.1 -n 3 >nul & del /f /q \"!PCC_SELF!\" & rmdir \"!PCC_BASE!\"\"";
                var psi = new ProcessStartInfo(SysExe("cmd.exe"), cmdArgs);
                psi.EnvironmentVariables["PCC_SELF"] = selfExe;
                psi.EnvironmentVariables["PCC_BASE"] = baseDir;
                psi.EnvironmentVariables["PCC_PING"] = SysExe("PING.EXE");
                psi.CreateNoWindow = true;
                psi.UseShellExecute = false;
                psi.WindowStyle = ProcessWindowStyle.Hidden;
                Process.Start(psi);
                log("Self-deletion scheduled via background task.");
            }
            catch (Exception ex)
            {
                log("Self deletion schedule failed: " + ex.Message);
            }
        }

        public static void GenerateReport(string reportFile, UninstallOptions opts, string baseDir, string journalStatus,
            List<int> stoppedPids, List<ComponentPlan> plan, List<string> logs)
        {
            if (string.IsNullOrEmpty(reportFile)) return;

            try
            {
                var report = JsonValue.NewObject();
                report["timestamp"] = JsonValue.From(DateTime.UtcNow.ToString("o"));
                report["application"] = JsonValue.From("PC Control Uninstaller");
                report["base_dir"] = JsonValue.From(baseDir);
                report["dry_run"] = JsonValue.From(opts.DryRun);
                report["sandbox"] = JsonValue.From(!string.IsNullOrEmpty(opts.SandboxDir));
                report["journal_status"] = JsonValue.From(journalStatus);
                report["conflict_policy"] = JsonValue.From(opts.ConflictPolicy.ToString().ToLower());

                var pidsArray = JsonValue.NewArray();
                foreach (int pid in stoppedPids) pidsArray.AsList.Add(JsonValue.From(pid));
                report["stopped_processes"] = pidsArray;

                var compsArray = JsonValue.NewArray();
                bool anyConflict = false;
                foreach (var item in plan)
                {
                    if (item.HasConflict) anyConflict = true;
                    var cObj = JsonValue.NewObject();
                    cObj["component_id"] = JsonValue.From(item.ComponentId);
                    cObj["category"] = JsonValue.From(item.Category);
                    cObj["description"] = JsonValue.From(item.Description);
                    cObj["existed_before"] = JsonValue.From(item.ExistedBefore);
                    cObj["has_conflict"] = JsonValue.From(item.HasConflict);
                    cObj["planned_action"] = JsonValue.From(item.PlannedAction);
                    cObj["execution_result"] = JsonValue.From(item.ExecutionResult);
                    compsArray.AsList.Add(cObj);
                }
                report["components"] = compsArray;
                report["conflicts_detected"] = JsonValue.From(anyConflict);

                var logArray = JsonValue.NewArray();
                foreach (string line in logs) logArray.AsList.Add(JsonValue.From(line));
                report["logs"] = logArray;

                Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(reportFile)));
                File.WriteAllText(reportFile, report.ToJsonString(2), new UTF8Encoding(false));
            }
            catch { }
        }
        #endregion
    }

    #region WinForms GUI Dialog
    public class UninstallForm : Form
    {
        private UninstallOptions _opts;
        private string _baseDir;
        private TextBox _txtLogs;
        private StyledProgressBar _progBar;
        private Button _btnUninstall;
        private Button _btnDryRun;
        private Button _btnCancel;
        private CheckBox _chkRestoreSystem;
        private CheckBox _chkRemoveShortcuts;
        private CheckBox _chkCleanAppData;
        private CheckBox _chkKeepUserData;
        private Label _lblStatus;
        private Label _lblPercent;
        private List<string> _logLines = new List<string>();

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
        private static readonly Color ColAmber = Color.FromArgb(245, 158, 11);

        [DllImport("dwmapi.dll")]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int attrValue, int attrSize);

        public UninstallForm(UninstallOptions opts)
        {
            _opts = opts;
            _baseDir = UninstallerEngine.ResolveBaseDir(_opts);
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

            using (var path = new GraphicsPath())
            {
                var glowBounds = new Rectangle(ClientSize.Width / 2 - 300, -150, 600, 270);
                path.AddEllipse(glowBounds);
                using (var pgb = new PathGradientBrush(path))
                {
                    pgb.CenterColor = Color.FromArgb(26, 255, 0, 51);
                    pgb.SurroundColors = new Color[] { Color.FromArgb(0, 10, 11, 13) };
                    g.FillPath(pgb, path);
                }
            }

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

                DrawBrandBadge(g, 26, 21, 44);

                using (var fTitle = new Font("Segoe UI", 13.5f, FontStyle.Bold))
                {
                    TextRenderer.DrawText(g, TitleText ?? "", fTitle, new Point(82, 14), ColText, TextFormatFlags.NoPrefix);
                }

                using (var fSub = new Font("Segoe UI", 8.75f, FontStyle.Regular))
                {
                    TextRenderer.DrawText(g, SubtitleText ?? "", fSub, new Rectangle(83, 41, Width - 110, 40), ColSubtext,
                        TextFormatFlags.WordBreak | TextFormatFlags.NoPrefix);
                }

                if (!string.IsNullOrEmpty(PillText))
                {
                    using (var fPill = new Font("Segoe UI", 8.5f, FontStyle.Bold))
                    {
                        Size ts = TextRenderer.MeasureText(g, PillText, fPill, new Size(200, 24), TextFormatFlags.NoPadding);
                        int pw = ts.Width + 32;
                        int ph = 26;
                        int px = Width - 26 - pw;
                        int py = 14;
                        var pillRect = new RectangleF(px, py, pw, ph);
                        using (var gp = RoundedRect(pillRect, 13f))
                        {
                            using (var br = new SolidBrush(ColSurface2))
                                g.FillPath(br, gp);
                            using (var pen = new Pen(ColCardBorder, 1f))
                                g.DrawPath(pen, gp);
                        }
                        using (var dotBr = new SolidBrush(ColBrandRed))
                        {
                            g.FillEllipse(dotBr, px + 11f, py + 9.5f, 7f, 7f);
                        }
                        TextRenderer.DrawText(g, PillText, fPill, new Rectangle(px + 22, py, pw - 26, ph), ColSubtext,
                            TextFormatFlags.VerticalCenter | TextFormatFlags.Left | TextFormatFlags.NoPadding);
                    }
                }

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

        private sealed class LogConsolePanel : Panel
        {
            public LogConsolePanel()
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

                var rect = new RectangleF(1f, 1f, Width - 2f, Height - 2f);
                using (var gp = RoundedRect(rect, 10f))
                {
                    using (var br = new SolidBrush(Color.FromArgb(13, 15, 18)))
                        g.FillPath(br, gp);
                    using (var pen = new Pen(Color.FromArgb(37, 41, 50), 1f))
                        g.DrawPath(pen, gp);
                }
            }
        }

        private sealed class StyledCheckBox : CheckBox
        {
            public bool IsAmberRow = false;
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
                if (IsAmberRow && Checked)
                {
                    rowBg = _hovered ? Color.FromArgb(40, 30, 14) : Color.FromArgb(32, 24, 12);
                    rowBorder = Color.FromArgb(115, 245, 158, 11);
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
                        Color checkFill = IsAmberRow ? ColAmber : ColBrandRed;
                        using (var br = new SolidBrush(checkFill))
                            g.FillPath(br, gpBox);
                        using (var pen = new Pen(IsAmberRow ? Color.FromArgb(15, 17, 21) : Color.White, 2f))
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

                Color textCol = !Enabled ? ColMuted : (IsAmberRow && Checked ? Color.FromArgb(253, 224, 71) : (Checked ? ColText : Color.FromArgb(208, 213, 222)));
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
            Text = L10n.T("PC Control — Деинсталляция и откат настроек", "PC Control — Видалення і відкат налаштувань", "PC Control — Uninstall and settings rollback");
            ClientSize = new Size(740, 612);
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = ColBg;
            ForeColor = ColText;
            Font = new Font("Segoe UI", 9.5f, FontStyle.Regular);
            FormBorderStyle = FormBorderStyle.FixedDialog;
            MaximizeBox = false;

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
                Height = 86,
                TitleText = L10n.T("PC Control — Полное удаление программы", "PC Control — Повне видалення програми", "PC Control — Complete removal"),
                SubtitleText = L10n.T("Программа корректно восстановит системные параметры Windows (реестр, брандмауэр),\n", "Програма коректно відновить системні параметри Windows (реєстр, брандмауер),\n", "The program restores Windows system settings (registry, firewall),\n") +
                               L10n.T("завершит фоновые процессы, удалит ярлыки и очистит временные профили.", "завершить фонові процеси, видалить ярлики й очистить тимчасові профілі.", "stops background processes, removes shortcuts and clears temporary profiles."),
                PillText = "PC Control · v2.5.2"
            };
            Controls.Add(pnlHeader);

            // Card 1: Rollback & Cleanup Options
            var cardOptions = new CardPanel
            {
                Location = new Point(26, 98),
                Size = new Size(688, 204),
                SectionTitle = L10n.T("Параметры удаления и отката", "Параметри видалення і відкату", "Uninstall & Rollback Options")
            };

            _chkRestoreSystem = new StyledCheckBox
            {
                Text = L10n.T("Восстановить исходные параметры Windows (Windows Hello, брандмауэр, автозапуск)", "Відновити початкові параметри Windows (Windows Hello, брандмауер, автозапуск)", "Restore the original Windows settings (Windows Hello, firewall, startup)"),
                Checked = true,
                Location = new Point(16, 36),
                Size = new Size(656, 36),
                Font = new Font("Segoe UI", 9.25f, FontStyle.Regular)
            };
            cardOptions.Controls.Add(_chkRestoreSystem);

            _chkRemoveShortcuts = new StyledCheckBox
            {
                Text = L10n.T("Удалить ярлыки программы из автозагрузки и с рабочего стола", "Видалити ярлики програми з автозавантаження та з робочого столу", "Remove the program shortcuts from Startup and the desktop"),
                Checked = true,
                Location = new Point(16, 76),
                Size = new Size(656, 36),
                Font = new Font("Segoe UI", 9.25f, FontStyle.Regular)
            };
            cardOptions.Controls.Add(_chkRemoveShortcuts);

            _chkCleanAppData = new StyledCheckBox
            {
                Text = L10n.T("Очистить кэш и локальные профили (%LOCALAPPDATA%\\PCControl)", "Очистити кеш і локальні профілі (%LOCALAPPDATA%\\PCControl)", "Clear the cache and local profiles (%LOCALAPPDATA%\\PCControl)"),
                Checked = true,
                Location = new Point(16, 116),
                Size = new Size(656, 36),
                Font = new Font("Segoe UI", 9.25f, FontStyle.Regular)
            };
            cardOptions.Controls.Add(_chkCleanAppData);

            _chkKeepUserData = new StyledCheckBox
            {
                Text = L10n.T("Сохранить пользовательские настройки (config.json и пресеты запуска)", "Зберегти налаштування користувача (config.json і сценарії запуску)", "Keep user settings (config.json and launch routines)"),
                Checked = false,
                IsAmberRow = true,
                Location = new Point(16, 156),
                Size = new Size(656, 36),
                Font = new Font("Segoe UI", 9.25f, FontStyle.Regular)
            };
            cardOptions.Controls.Add(_chkKeepUserData);
            Controls.Add(cardOptions);

            // Card 2: Progress & Live Log Console
            var cardLogs = new CardPanel
            {
                Location = new Point(26, 314),
                Size = new Size(688, 220),
                SectionTitle = L10n.T("Состояние и журнал операций", "Стан і журнал операцій", "Status & Operation Log")
            };

            _lblStatus = new Label
            {
                Text = L10n.T("Готов к деинсталляции.", "Готово до видалення.", "Ready to uninstall."),
                Location = new Point(18, 34),
                Size = new Size(580, 20),
                Font = new Font("Segoe UI", 9.25f, FontStyle.Bold),
                ForeColor = ColText,
                BackColor = Color.Transparent
            };
            cardLogs.Controls.Add(_lblStatus);

            _lblPercent = new Label
            {
                Text = "0%",
                Location = new Point(604, 34),
                Size = new Size(66, 20),
                TextAlign = ContentAlignment.MiddleRight,
                Font = new Font("Segoe UI", 9.25f, FontStyle.Bold),
                ForeColor = ColBrandRed,
                BackColor = Color.Transparent
            };
            cardLogs.Controls.Add(_lblPercent);

            _progBar = new StyledProgressBar
            {
                Location = new Point(18, 58),
                Size = new Size(652, 12),
                Style = ProgressBarStyle.Continuous,
                Value = 0
            };
            cardLogs.Controls.Add(_progBar);

            var logConsole = new LogConsolePanel
            {
                Location = new Point(18, 80),
                Size = new Size(652, 124)
            };

            _txtLogs = new TextBox
            {
                Multiline = true,
                ReadOnly = true,
                BorderStyle = BorderStyle.None,
                ScrollBars = ScrollBars.None,
                BackColor = Color.FromArgb(13, 15, 18),
                ForeColor = Color.FromArgb(212, 218, 228),
                Location = new Point(12, 10),
                Size = new Size(628, 104),
                Font = new Font("Consolas", 9f)
            };
            logConsole.Controls.Add(_txtLogs);
            cardLogs.Controls.Add(logConsole);
            Controls.Add(cardLogs);

            // Bottom Footer Buttons
            int btnY = 558;
            _btnUninstall = new StyledButton
            {
                Text = L10n.T("Удалить программу", "Видалити програму", "Uninstall"),
                IsPrimary = true,
                Size = new Size(176, 38),
                Location = new Point(26, btnY),
                BackColor = ColBrandRed,
                ForeColor = Color.White,
                Font = new Font("Segoe UI", 9.75f, FontStyle.Bold)
            };
            _btnUninstall.Click += (s, e) => RunUninstall(false);
            Controls.Add(_btnUninstall);

            _btnDryRun = new StyledButton
            {
                Text = L10n.T("Проверить (Dry Run)", "Перевірити (Dry Run)", "Check (dry run)"),
                Size = new Size(176, 38),
                Location = new Point(212, btnY),
                BackColor = ColSurface2,
                ForeColor = ColText,
                Font = new Font("Segoe UI", 9.5f, FontStyle.Bold)
            };
            _btnDryRun.Click += (s, e) => RunUninstall(true);
            Controls.Add(_btnDryRun);

            _btnCancel = new StyledButton
            {
                Text = L10n.T("Отмена", "Скасувати", "Cancel"),
                Size = new Size(116, 38),
                Location = new Point(598, btnY),
                BackColor = ColSurface2,
                ForeColor = ColText,
                Font = new Font("Segoe UI", 9.5f, FontStyle.Bold)
            };
            _btnCancel.Click += (s, e) => Close();
            Controls.Add(_btnCancel);

            ActiveControl = _btnUninstall;
        }

        private void AppendLog(string message)
        {
            string line = string.Format("[{0:HH:mm:ss}] {1}", DateTime.Now, message);
            _logLines.Add(line);
            if (InvokeRequired)
            {
                Invoke(new Action<string>(AppendLog), message);
                return;
            }
            if (_logLines.Count > 6 && _txtLogs.ScrollBars == ScrollBars.None)
            {
                _txtLogs.ScrollBars = ScrollBars.Vertical;
            }
            _txtLogs.AppendText(line + Environment.NewLine);
        }

        private void RunUninstall(bool dryRun)
        {
            _btnUninstall.Enabled = false;
            _btnDryRun.Enabled = false;
            _chkRestoreSystem.Enabled = false;
            _chkRemoveShortcuts.Enabled = false;
            _chkCleanAppData.Enabled = false;
            _chkKeepUserData.Enabled = false;

            _opts.DryRun = dryRun;
            _opts.RestoreSystemSettings = _chkRestoreSystem.Checked;
            _opts.RemoveShortcuts = _chkRemoveShortcuts.Checked;
            _opts.CleanLocalAppCache = _chkCleanAppData.Checked;
            _opts.KeepUserData = _chkKeepUserData.Checked;

            var t = new Thread(() =>
            {
                try
                {
                    UpdateStatus(L10n.T("Чтение системного журнала...", "Читання системного журналу...", "Reading the system journal..."), 15);
                    string jStatus, jPath;
                    var journal = UninstallerEngine.LoadJournal(_baseDir, _opts, out jStatus, out jPath);
                    AppendLog("System state journal: " + jStatus + (jPath != null ? " (" + jPath + ")" : ""));

                    UpdateStatus(L10n.T("Проверка фоновых процессов...", "Перевірка фонових процесів...", "Checking background processes..."), 30);
                    var pids = UninstallerEngine.StopOwnedProcesses(_baseDir, _opts, AppendLog);

                    UpdateStatus(L10n.T("Построение плана отката настроек...", "Побудова плану відкату налаштувань...", "Building the settings rollback plan..."), 50);
                    var plan = UninstallerEngine.BuildPlan(_baseDir, journal, jStatus, _opts, AppendLog);

                    // Check for conflicts
                    foreach (var item in plan)
                    {
                        if (item.HasConflict && !dryRun)
                        {
                            var res = MessageBox.Show(
                                L10n.T("Обнаружен конфликт системных настроек:\n", "Виявлено конфлікт системних налаштувань:\n", "A system settings conflict was found:\n") +
                                item.Description + "\n\n" +
                                L10n.T("Параметр был изменён вручную после работы программы.\n\n", "Параметр змінено вручну після роботи програми.\n\n", "The setting was changed manually after the program changed it.\n\n") +
                                L10n.T("Нажмите 'Да' (рекомендуется), чтобы сохранить текущую настройку пользователя.\n", "Натисніть «Так» (рекомендовано), щоб зберегти поточне налаштування користувача.\n", "Press 'Yes' (recommended) to keep the current user setting.\n") +
                                L10n.T("Нажмите 'Нет', чтобы принудительно восстановить первоначальное значение Windows.", "Натисніть «Ні», щоб примусово відновити початкове значення Windows.", "Press 'No' to force the original Windows value back."),
                                L10n.T("Конфликт системных параметров", "Конфлікт системних параметрів", "System settings conflict"),
                                MessageBoxButtons.YesNo,
                                MessageBoxIcon.Question);

                            if (res == DialogResult.No)
                            {
                                item.PlannedAction = item.ExistedBefore ? "RESTORE_DWORD" : "DELETE_VALUE";
                            }
                        }
                    }

                    UpdateStatus(L10n.T("Выполнение отката настроек...", "Виконання відкату налаштувань...", "Rolling back the settings..."), 70);
                    UninstallerEngine.ExecutePlan(plan, journal, _baseDir, _opts, AppendLog);
                    if (_opts.RestoreSystemSettings)
                        UninstallerEngine.RemoveProgramFirewallRules(_baseDir, _opts, AppendLog);
                    UninstallerEngine.RemoveDesktopShortcut(_baseDir, _opts, AppendLog);

                    UpdateStatus(L10n.T("Очистка временных файлов и кэша...", "Очищення тимчасових файлів і кешу...", "Clearing temporary files and cache..."), 85);
                    UninstallerEngine.CleanAppDataAndFiles(_baseDir, _opts, AppendLog);

                    var remaining = dryRun ? new List<string>() : UninstallerEngine.ListRemainingEntries(_baseDir);
                    if (remaining.Count > 0) AppendLog("Left in the folder (not PC Control files or in use): " + string.Join(", ", remaining.ToArray()));

                    UninstallerEngine.GenerateReport(_opts.ReportFile, _opts, _baseDir, jStatus, pids, plan, _logLines);

                    UpdateStatus(dryRun ? L10n.T("Проверка завершена без изменений.", "Перевірку завершено без змін.", "Check finished without changes.") : L10n.T("Деинсталляция успешно завершена!", "Видалення завершено!", "Uninstall finished!"), 100);

                    if (!dryRun)
                    {
                        UninstallerEngine.ScheduleSelfDeletion(_baseDir, _opts, AppendLog);
                        string doneMsg = L10n.T("PC Control успешно удалён. Системные настройки восстановлены.", "PC Control видалено. Системні налаштування відновлено.", "PC Control was removed. System settings were restored.");
                        if (remaining.Count > 0)
                        {
                            doneMsg += L10n.T("\n\nВ папке ", "\n\nУ теці ", "\n\nThe folder ") + _baseDir + L10n.T(" остались файлы, которые не принадлежат PC Control (или были открыты), поэтому папка не удалена:\n  ", " лишилися файли, що не належать PC Control (або були відкриті), тому теку не видалено:\n  ", " still has files that do not belong to PC Control (or were open), so it was not deleted:\n  ") +
                                       string.Join("\n  ", remaining.GetRange(0, Math.Min(10, remaining.Count)).ToArray()) +
                                       (remaining.Count > 10 ? "\n  …" : "");
                        }
                        MessageBox.Show(doneMsg, "PC Control", MessageBoxButtons.OK, MessageBoxIcon.Information);
                        Invoke(new Action(Close));
                    }
                    else
                    {
                        Invoke(new Action(() => {
                            _btnUninstall.Enabled = true;
                            _btnDryRun.Enabled = true;
                            _btnCancel.Text = L10n.T("Закрыть", "Закрити", "Close");
                        }));
                    }
                }
                catch (Exception ex)
                {
                    AppendLog("ERROR: " + ex.Message);
                    UpdateStatus(L10n.T("Ошибка деинсталляции: ", "Помилка видалення: ", "Uninstall error: ") + ex.Message, 100);
                    Invoke(new Action(() => {
                        _btnUninstall.Enabled = true;
                        _btnDryRun.Enabled = true;
                    }));
                }
            });
            t.IsBackground = true;
            t.Start();
        }

        private void UpdateStatus(string text, int progress)
        {
            if (InvokeRequired)
            {
                Invoke(new Action<string, int>(UpdateStatus), text, progress);
                return;
            }
            int clamped = Math.Min(100, Math.Max(0, progress));
            _lblStatus.Text = text;
            _progBar.Value = clamped;
            if (_lblPercent != null)
            {
                _lblPercent.Text = clamped + "%";
                _lblPercent.ForeColor = clamped >= 100 ? ColOkGreen : ColBrandRed;
            }
        }
    }
    #endregion

    public static class Program
    {
        [STAThread]
        public static bool IsDevelopmentFolder(string baseDir)
        {
            try
            {
                if (string.IsNullOrEmpty(baseDir)) return false;
                return Directory.Exists(Path.Combine(baseDir, ".git"))
                    || File.Exists(Path.Combine(baseDir, ".git"))
                    || File.Exists(Path.Combine(baseDir, "Cargo.toml"))
                    || File.Exists(Path.Combine(baseDir, "streamer_rs", "Cargo.toml"))
                    || File.Exists(Path.Combine(baseDir, "media_helper_rs", "Cargo.toml"));
            }
            catch
            {
                return false;
            }
        }

        public static int Main(string[] args)
        {
            var opts = new UninstallOptions();

            // Check environment variable for sandbox
            string envSandbox = Environment.GetEnvironmentVariable("PC_CONTROL_SANDBOX_DIR");
            if (!string.IsNullOrEmpty(envSandbox))
            {
                opts.SandboxDir = envSandbox;
            }

            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i].ToLowerInvariant();
                if (a == "--silent" || a == "--headless" || a == "-s")
                {
                    opts.Silent = true;
                }
                else if (a == "--dry-run")
                {
                    opts.DryRun = true;
                }
                else if (a == "--no-self-delete")
                {
                    opts.NoSelfDelete = true;
                }
                else if (a == "--keep-user-data")
                {
                    opts.KeepUserData = true;
                }
                else if (a == "--sandbox-dir" && i + 1 < args.Length)
                {
                    opts.SandboxDir = args[++i];
                }
                else if (a == "--report-file" && i + 1 < args.Length)
                {
                    opts.ReportFile = args[++i];
                }
                else if (a == "--conflict-policy" && i + 1 < args.Length)
                {
                    string pol = args[++i].ToLowerInvariant();
                    if (pol == "restore") opts.ConflictPolicy = ConflictResolutionPolicy.Restore;
                    else opts.ConflictPolicy = ConflictResolutionPolicy.Keep;
                }
                else if (a == "--help" || a == "-h" || a == "/?")
                {
                    UninstallerEngine.EnsureConsoleOutput();
                    Console.WriteLine("PC Control Safe Uninstaller");
                    Console.WriteLine("Usage: Uninstall.exe [options]");
                    Console.WriteLine("  --silent, --headless      Run without GUI");
                    Console.WriteLine("  --dry-run                 Analyze and plan without changing system");
                    Console.WriteLine("  --sandbox-dir <path>      Run strictly inside isolated mock sandbox");
                    Console.WriteLine("  --conflict-policy <keep|restore> Conflict handling policy (default: keep)");
                    Console.WriteLine("  --keep-user-data          Preserve config.json and launch presets");
                    Console.WriteLine("  --report-file <path>      Output JSON uninstall execution report");
                    Console.WriteLine("  --no-self-delete          Do not schedule self-deletion");
                    return 0;
                }
            }

            // QA L-7: a development checkout (.git / Rust sources) is not an installation. The uninstaller
            // used to delete android_app, tests, streamer_rs, media_helper_rs, docs, .gitignore ... there.
            if (string.IsNullOrEmpty(opts.SandboxDir) && !opts.DryRun)
            {
                string devBase = UninstallerEngine.ResolveBaseDir(opts);
                if (IsDevelopmentFolder(devBase))
                {
                    string msg = L10n.T("Эта папка — рабочая копия разработчика (есть .git или исходники Rust), а не установленная программа. ", "Ця тека — робоча копія розробника (є .git або вихідні коди Rust), а не встановлена програма. ", "This folder is a developer working copy (.git or Rust sources), not an installed program. ")
                        + L10n.T("Удаление отменено, чтобы не стереть исходный код.\n\n", "Видалення скасовано, щоб не стерти вихідний код.\n\n", "Uninstall cancelled so that the source code is not erased.\n\n") + devBase;
                    if (opts.Silent)
                    {
                        UninstallerEngine.EnsureConsoleOutput();
                        Console.WriteLine("REFUSED: development folder (.git / Cargo.toml): " + devBase);
                    }
                    else
                    {
                        MessageBox.Show(msg, "PC Control", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                    }
                    return 3;
                }
            }

            // If running on real system without admin rights and not in sandbox, request elevation -
            // QA P-8: only when something really needs it (firewall rules, HKLM / adapter settings, a
            // folder the user cannot write to); never for --dry-run. A per-user install is removed
            // without a UAC prompt.
            if (string.IsNullOrEmpty(opts.SandboxDir) && !opts.DryRun && !UninstallerEngine.IsAdministrator()
                && UninstallerEngine.NeedsElevation(opts))
            {
                try
                {
                    var psi = new ProcessStartInfo();
                    psi.FileName = Process.GetCurrentProcess().MainModule.FileName;
                    var sbArgs = new StringBuilder();
                    foreach (string arg in args)
                    {
                        if (arg.Contains(" ")) sbArgs.AppendFormat("\"{0}\" ", arg);
                        else sbArgs.AppendFormat("{0} ", arg);
                    }
                    psi.Arguments = sbArgs.ToString().Trim();
                    psi.Verb = "runas";
                    psi.UseShellExecute = true;
                    Process.Start(psi);
                    return 0;
                }
                catch (Exception ex)
                {
                    if (!opts.Silent)
                    {
                        MessageBox.Show(L10n.T("Для восстановления системных параметров Windows требуются права администратора: ", "Для відновлення системних параметрів Windows потрібні права адміністратора: ", "Administrator rights are required to restore Windows system settings: ") + ex.Message, "PC Control", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                    }
                }
            }

            if (!opts.Silent)
            {
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                Application.Run(new UninstallForm(opts));
                return 0;
            }

            // Headless / CLI execution
            UninstallerEngine.EnsureConsoleOutput();
            var logLines = new List<string>();
            Action<string> log = msg => {
                string line = string.Format("[{0:HH:mm:ss}] {1}", DateTime.Now, msg);
                logLines.Add(line);
                Console.WriteLine(line);
            };

            log("Starting PC Control silent uninstaller...");
            string baseDir = UninstallerEngine.ResolveBaseDir(opts);
            log("Base directory: " + baseDir);
            if (!string.IsNullOrEmpty(opts.SandboxDir)) log("SANDBOX MODE: " + opts.SandboxDir);
            if (opts.DryRun) log("DRY-RUN MODE ENABLED");

            string journalStatus, journalPath;
            var journal = UninstallerEngine.LoadJournal(baseDir, opts, out journalStatus, out journalPath);
            log("Journal status: " + journalStatus + (journalPath != null ? " (" + journalPath + ")" : ""));

            var pids = UninstallerEngine.StopOwnedProcesses(baseDir, opts, log);
            var plan = UninstallerEngine.BuildPlan(baseDir, journal, journalStatus, opts, log);

            UninstallerEngine.ExecutePlan(plan, journal, baseDir, opts, log);
            if (opts.RestoreSystemSettings)
                UninstallerEngine.RemoveProgramFirewallRules(baseDir, opts, log);
            UninstallerEngine.RemoveDesktopShortcut(baseDir, opts, log);
            UninstallerEngine.CleanAppDataAndFiles(baseDir, opts, log);
            if (!opts.DryRun)
            {
                var remaining = UninstallerEngine.ListRemainingEntries(baseDir);
                if (remaining.Count > 0) log("Left in the folder (not PC Control files or in use): " + string.Join(", ", remaining.ToArray()));
            }

            UninstallerEngine.GenerateReport(opts.ReportFile, opts, baseDir, journalStatus, pids, plan, logLines);

            if (!opts.DryRun)
            {
                UninstallerEngine.ScheduleSelfDeletion(baseDir, opts, log);
            }

            log("Uninstallation complete.");
            return 0;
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
