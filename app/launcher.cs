using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;

// StreamClipper.exe: запускает окно программы (app\gui.py) из папки, где лежит exe.
// Заодно держит ярлык в меню «Пуск» с тем же AppUserModelID, что у окна программы, —
// так Windows показывает на панели задач «StreamClipper» и его иконку, а не «Python».
class Launcher
{
    const string APP_ID = "StreamClipper.App";

    [STAThread]
    static void Main(string[] args)
    {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        // свой переносной Python (python\), а у старых установок — .venv
        string pyw = Path.Combine(Path.Combine(root, "python"), "pythonw.exe");
        if (!File.Exists(pyw)) pyw = Path.Combine(Path.Combine(Path.Combine(root, ".venv"), "Scripts"), "pythonw.exe");
        string gui = Path.Combine(Path.Combine(root, "app"), "gui.py");
        if (!File.Exists(pyw) || !File.Exists(gui))
        {
            MessageBox.Show("Не найдена установка. Запусти StreamClipperSetup.exe ещё раз.", "StreamClipper",
                            MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }
        try { EnsureStartMenuShortcut(Application.ExecutablePath, root); } catch { }
        string extra = args.Length > 0 ? " " + string.Join(" ", args) : "";
        ProcessStartInfo psi = new ProcessStartInfo(pyw, "\"" + gui + "\"" + extra);
        psi.WorkingDirectory = root;
        psi.UseShellExecute = false;
        Process.Start(psi);
    }

    static void EnsureStartMenuShortcut(string exe, string root)
    {
        string dir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "");
        string lnk = Path.Combine(dir, "StreamClipper.lnk");
        string mark = Path.Combine(Path.Combine(root, "temp"), "shortcut.txt");
        if (File.Exists(lnk) && File.Exists(mark) && File.ReadAllText(mark) == exe) return;

        IShellLinkW link = (IShellLinkW)new CShellLink();
        link.SetPath(exe);
        link.SetWorkingDirectory(root);
        link.SetIconLocation(exe, 0);
        link.SetDescription("StreamClipper — нарезки Twitch-стримов");
        IPropertyStore store = (IPropertyStore)link;
        PropertyKey key = new PropertyKey(new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), 5); // System.AppUserModel.ID
        PropVariant v = PropVariant.FromString(APP_ID);
        store.SetValue(ref key, ref v);
        store.Commit();
        v.Clear();
        ((IPersistFile)link).Save(lnk, true);
        Directory.CreateDirectory(Path.GetDirectoryName(mark));
        File.WriteAllText(mark, exe);
    }

    [ComImport, Guid("00021401-0000-0000-C000-000000000046")]
    class CShellLink { }

    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("000214F9-0000-0000-C000-000000000046")]
    interface IShellLinkW
    {
        void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder f, int cch, IntPtr fd, uint flags);
        void GetIDList(out IntPtr ppidl);
        void SetIDList(IntPtr pidl);
        void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder name, int cch);
        void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string name);
        void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder dir, int cch);
        void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string dir);
        void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder args, int cch);
        void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string args);
        void GetHotkey(out short hotkey);
        void SetHotkey(short hotkey);
        void GetShowCmd(out int showCmd);
        void SetShowCmd(int showCmd);
        void GetIconLocation([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder path, int cch, out int icon);
        void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string path, int icon);
        void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string path, uint reserved);
        void Resolve(IntPtr hwnd, uint flags);
        void SetPath([MarshalAs(UnmanagedType.LPWStr)] string file);
    }

    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("0000010b-0000-0000-C000-000000000046")]
    interface IPersistFile
    {
        void GetClassID(out Guid clsid);
        [PreserveSig] int IsDirty();
        void Load([MarshalAs(UnmanagedType.LPWStr)] string file, uint mode);
        void Save([MarshalAs(UnmanagedType.LPWStr)] string file, [MarshalAs(UnmanagedType.Bool)] bool remember);
        void SaveCompleted([MarshalAs(UnmanagedType.LPWStr)] string file);
        void GetCurFile([MarshalAs(UnmanagedType.LPWStr)] out string file);
    }

    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99")]
    interface IPropertyStore
    {
        void GetCount(out uint count);
        void GetAt(uint index, out PropertyKey key);
        void GetValue(ref PropertyKey key, out PropVariant value);
        void SetValue(ref PropertyKey key, ref PropVariant value);
        void Commit();
    }

    [StructLayout(LayoutKind.Sequential, Pack = 4)]
    struct PropertyKey
    {
        public Guid fmtid;
        public uint pid;
        public PropertyKey(Guid f, uint p) { fmtid = f; pid = p; }
    }

    [StructLayout(LayoutKind.Explicit)]
    struct PropVariant
    {
        [FieldOffset(0)] public ushort vt;
        [FieldOffset(8)] public IntPtr ptr;
        [FieldOffset(8)] public long pad1;   // PROPVARIANT занимает 16/24 байта — держим размер
        [FieldOffset(16)] public long pad2;

        public static PropVariant FromString(string s)
        {
            PropVariant v = new PropVariant();
            v.vt = 31; // VT_LPWSTR
            v.ptr = Marshal.StringToCoTaskMemUni(s);
            return v;
        }

        public void Clear()
        {
            if (ptr != IntPtr.Zero) { Marshal.FreeCoTaskMem(ptr); ptr = IntPtr.Zero; }
        }
    }
}
