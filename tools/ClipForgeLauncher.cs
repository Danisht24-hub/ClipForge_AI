// Windows desktop bootstrap. Runtime dependencies and user media stay local.
using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;
internal static class ClipForgeLauncher {
    [STAThread]
    public static int Main(string[] args) {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        string python = Path.Combine(root, @".venv\Scripts\python.exe");
        string desktop = Path.Combine(root, "clipforge_desktop.py");
        string setup = Path.Combine(root, "Setup_ClipForge.cmd");
        string ready = Path.Combine(root, ".clipforge-runtime-ready");
        bool selfTest = args.Length == 1 && args[0] == "--self-test";
        try {
            if (!File.Exists(desktop)) throw new FileNotFoundException("Extract the full ClipForge folder before launching.");
            if (selfTest) return File.Exists(python) && File.Exists(setup) ? 0 : 2;
            if (!File.Exists(python) || !File.Exists(ready)) {
                if (!File.Exists(setup)) throw new FileNotFoundException("Setup_ClipForge.cmd is missing.");
                if (MessageBox.Show("ClipForge setup has not completed. Install or repair its local runtime now? Python 3.11 and FFmpeg are required on PATH.", "ClipForge setup", MessageBoxButtons.OKCancel, MessageBoxIcon.Information) != DialogResult.OK) return 0;
                Process.Start(new ProcessStartInfo(setup) { WorkingDirectory = root, UseShellExecute = true });
                return 0;
            }
            Process.Start(new ProcessStartInfo(python, "clipforge_desktop.py") { WorkingDirectory = root, UseShellExecute = false });
            return 0;
        } catch (Exception ex) {
            if (!selfTest) MessageBox.Show(ex.Message, "ClipForge could not start", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
