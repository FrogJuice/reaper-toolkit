// Runs a process on a private, never-shown Windows desktop so none of its windows or dialogs
// appear on the user's screen. A watchdog logs and dismisses dialogs from THAT process only.
// The process is stopped on timeout (only the process we started).
using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

public static class TkHiddenDesktop
{
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct STARTUPINFO { public int cb; public string lpReserved; public string lpDesktop; public string lpTitle;
        public int dwX, dwY, dwXSize, dwYSize, dwXCountChars, dwYCountChars, dwFillAttribute, dwFlags;
        public short wShowWindow, cbReserved2; public IntPtr lpReserved2, hStdInput, hStdOutput, hStdError; }
    [StructLayout(LayoutKind.Sequential)]
    struct PROCESS_INFORMATION { public IntPtr hProcess, hThread; public int dwProcessId, dwThreadId; }

    delegate bool EnumProc(IntPtr h, IntPtr l);
    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern IntPtr CreateDesktop(string name, IntPtr dev, IntPtr devmode, int flags, uint access, IntPtr sa);
    [DllImport("user32.dll")] static extern bool CloseDesktop(IntPtr h);
    [DllImport("user32.dll")] static extern bool EnumDesktopWindows(IntPtr desk, EnumProc f, IntPtr l);
    [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr p, EnumProc f, IntPtr l);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr SendMessageTimeout(IntPtr h, int m, IntPtr w, StringBuilder l, int flags, int timeout, out IntPtr res);
    [DllImport("user32.dll")] static extern IntPtr SendMessageTimeout(IntPtr h, int m, IntPtr w, IntPtr l, int flags, int timeout, out IntPtr res);
    [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h, int m, IntPtr w, IntPtr l);
    [DllImport("user32.dll")] static extern int GetDlgCtrlID(IntPtr h);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool CreateProcess(string app, StringBuilder cmd, IntPtr pa, IntPtr ta, bool inherit, int flags,
        IntPtr env, string cwd, ref STARTUPINFO si, out PROCESS_INFORMATION pi);
    [DllImport("kernel32.dll")] static extern uint WaitForSingleObject(IntPtr h, uint ms);
    [DllImport("kernel32.dll")] static extern bool TerminateProcess(IntPtr h, uint code);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
    [DllImport("kernel32.dll")] static extern bool GetExitCodeProcess(IntPtr h, out uint code);

    const int WM_GETTEXT = 0x000D, WM_CLOSE = 0x0010, BM_CLICK = 0x00F5, SMTO_ABORTIFHUNG = 2;
    const uint GENERIC_ALL = 0x10000000;

    // Plugin/FX windows we intentionally open; never dismissed.
    static readonly string[] KeepPrefixes = { "VST3:", "VST:", "VSTi:", "VST3i:", "JS:", "CLAP:", "FX:" };
    // Button preference when dismissing a dialog (first match wins).
    static readonly string[] Prefer = { "No", "&No", "Don't save", "Do&n't save", "Still evaluating", "&Still evaluating",
                                        "Terminate VST", "OK", "&OK", "Close", "&Close" };
    // Progress dialogs (peak building, plugin scan) finish on their own: leave them alone.
    static readonly string[] ProgressText = { "Analyzing", "Building peaks", "Scanning", "Loading" };

    /// Optional: called (on the Run thread) for every visible plugin window (title starts with a
    /// KeepPrefixes entry), e.g. to capture it. Null = off.
    public static Action<IntPtr, string> PluginWindowHook;

    static string Text(IntPtr h)
    {
        var sb = new StringBuilder(2048); IntPtr r;
        SendMessageTimeout(h, WM_GETTEXT, (IntPtr)2048, sb, SMTO_ABORTIFHUNG, 200, out r);
        return sb.ToString();
    }
    static string Cls(IntPtr h) { var sb = new StringBuilder(128); GetClassName(h, sb, 128); return sb.ToString(); }

    /// Returns the process exit code, or -1 if it was stopped on timeout.
    public static int Run(string exe, string args, string cwd, int timeoutMs, string logPath)
    {
        string deskName = "tk-hidden-" + Guid.NewGuid().ToString("N").Substring(0, 8);
        IntPtr desk = CreateDesktop(deskName, IntPtr.Zero, IntPtr.Zero, 0, GENERIC_ALL, IntPtr.Zero);
        if (desk == IntPtr.Zero) throw new Exception("CreateDesktop failed: " + Marshal.GetLastWin32Error());
        var log = new StreamWriter(logPath, true) { AutoFlush = true };
        log.WriteLine(DateTime.Now.ToString("HH:mm:ss") + " start on desktop " + deskName + ": " + exe + " " + args);
        try
        {
            var si = new STARTUPINFO(); si.cb = Marshal.SizeOf(si); si.lpDesktop = "WinSta0\\" + deskName;
            PROCESS_INFORMATION pi;
            if (!CreateProcess(exe, new StringBuilder("\"" + exe + "\" " + args), IntPtr.Zero, IntPtr.Zero, false, 0,
                               IntPtr.Zero, cwd, ref si, out pi))
                throw new Exception("CreateProcess failed: " + Marshal.GetLastWin32Error());
            uint pid = (uint)pi.dwProcessId;
            var dismissedAt = new Dictionary<IntPtr, DateTime>();
            var start = DateTime.Now;
            while (WaitForSingleObject(pi.hProcess, 400) != 0)
            {
                if ((DateTime.Now - start).TotalMilliseconds > timeoutMs)
                {
                    log.WriteLine(DateTime.Now.ToString("HH:mm:ss") + " TIMEOUT: terminating pid " + pid);
                    TerminateProcess(pi.hProcess, 99);
                    WaitForSingleObject(pi.hProcess, 5000);
                    break;
                }
                var wins = new List<IntPtr>();
                EnumDesktopWindows(desk, (h, l) => { uint p; GetWindowThreadProcessId(h, out p);
                    if (p == pid && IsWindowVisible(h) && Cls(h) == "#32770") wins.Add(h); return true; }, IntPtr.Zero);
                foreach (var w in wins)
                {
                    string title = Text(w);
                    bool keep = false;
                    foreach (var k in KeepPrefixes) if (title.StartsWith(k)) keep = true;
                    if (keep) { if (PluginWindowHook != null) PluginWindowHook(w, title); continue; }
                    DateTime last;
                    if (dismissedAt.TryGetValue(w, out last) && (DateTime.Now - last).TotalSeconds < 2) continue;
                    // collect texts and buttons
                    var texts = new StringBuilder(); var buttons = new List<IntPtr>(); bool progress = false;
                    EnumChildWindows(w, (c, l) => { string t = Text(c); string cl = Cls(c);
                        if (cl == "msctls_progress32") progress = true;
                        if (cl == "Button") buttons.Add(c);
                        else if (t.Length > 0 && cl == "Static") {
                            foreach (var pt in ProgressText) if (t.StartsWith(pt)) progress = true;
                            texts.Append(" | " + t.Replace("\r", " ").Replace("\n", " ")); }
                        return true; }, IntPtr.Zero);
                    if (progress) continue;
                    IntPtr pick = IntPtr.Zero; string pickName = "WM_CLOSE";
                    foreach (var want in Prefer)
                    {
                        foreach (var b in buttons) if (Text(b) == want) { pick = b; pickName = want; break; }
                        if (pick != IntPtr.Zero) break;
                    }
                    log.WriteLine(DateTime.Now.ToString("HH:mm:ss") + " DIALOG \"" + title + "\"" + texts + "  -> " + pickName);
                    IntPtr res;
                    if (pick != IntPtr.Zero) SendMessageTimeout(pick, BM_CLICK, IntPtr.Zero, IntPtr.Zero, SMTO_ABORTIFHUNG, 500, out res);
                    else PostMessage(w, WM_CLOSE, IntPtr.Zero, IntPtr.Zero);
                    dismissedAt[w] = DateTime.Now;
                }
            }
            uint code; GetExitCodeProcess(pi.hProcess, out code);
            CloseHandle(pi.hThread); CloseHandle(pi.hProcess);
            log.WriteLine(DateTime.Now.ToString("HH:mm:ss") + " exit code " + code);
            return code == 99 ? -1 : (int)code;
        }
        finally { log.Dispose(); CloseDesktop(desk); }
    }
}
