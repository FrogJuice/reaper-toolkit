// Captures a window (also on a hidden desktop) to PNG with PrintWindow. Used by the hidden-REAPER
// tests to look at plugin GUIs without anything appearing on the user's screen.
using System;
using System.Drawing;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;

public static class TkWindowCapture
{
    [StructLayout(LayoutKind.Sequential)] struct RECT { public int L, T, R, B; }
    [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr h, out RECT r);
    [DllImport("user32.dll")] static extern bool PrintWindow(IntPtr h, IntPtr hdc, uint flags);
    [DllImport("user32.dll")] static extern bool SetProcessDPIAware();
    static bool dpiSet = false;

    static DateTime last = DateTime.MinValue;
    static int count = 0;
    public static string Dir;
    public static int Max = 40;
    public static double EverySec = 1.5;

    public static void Hook(IntPtr h, string title)
    {
        if (Dir == null || count >= Max || (DateTime.Now - last).TotalSeconds < EverySec) return;
        last = DateTime.Now;
        if (!dpiSet) { SetProcessDPIAware(); dpiSet = true; }   // physical-pixel window rects
        RECT r; if (!GetWindowRect(h, out r)) return;
        int w = r.R - r.L, hh = r.B - r.T; if (w < 10 || hh < 10) return;
        using (var bmp = new Bitmap(w, hh, PixelFormat.Format32bppArgb))
        {
            using (var g = Graphics.FromImage(bmp))
            {
                IntPtr dc = g.GetHdc();
                bool ok = PrintWindow(h, dc, 2);   // PW_RENDERFULLCONTENT
                g.ReleaseHdc(dc);
                if (!ok) return;
            }
            bmp.Save(System.IO.Path.Combine(Dir, string.Format("capture_{0:D2}.png", count)), ImageFormat.Png);
        }
        count++;
    }
}
