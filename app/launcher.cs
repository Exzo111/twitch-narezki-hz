using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

// StreamClipper.exe: запускает окно программы (app\gui.py) из папки, где лежит exe.
class Launcher
{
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
        string extra = args.Length > 0 ? " " + string.Join(" ", args) : "";
        ProcessStartInfo psi = new ProcessStartInfo(pyw, "\"" + gui + "\"" + extra);
        psi.WorkingDirectory = root;
        psi.UseShellExecute = false;
        Process.Start(psi);
    }
}
