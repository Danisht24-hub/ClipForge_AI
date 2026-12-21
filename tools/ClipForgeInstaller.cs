// Single-file Windows installer bootstrap. Installs into a new per-user folder.
using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Windows.Forms;
internal static class ClipForgeInstaller {
    static void Extract(string root) {
        string prefix = Path.GetFullPath(root).TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar;
        using (Stream input = Assembly.GetExecutingAssembly().GetManifestResourceStream("ClipForge.Payload.zip")) {
            if (input == null) throw new InvalidDataException("The installer payload is missing.");
            using (ZipArchive zip = new ZipArchive(input, ZipArchiveMode.Read)) {
                foreach (ZipArchiveEntry entry in zip.Entries) {
                    string[] parts = entry.FullName.Split('/');
                    foreach (string part in parts) {
                        if (part.Length == 0 || part == "." || part == ".." || part.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0 || part.EndsWith(".") || part.EndsWith(" "))
                            throw new InvalidDataException("Unsafe installer path.");
                    }
                    string file = Path.GetFullPath(Path.Combine(root, String.Join(Path.DirectorySeparatorChar.ToString(),parts)));
                    if (!file.StartsWith(prefix,StringComparison.OrdinalIgnoreCase)) throw new InvalidDataException("Installer path escaped its folder.");
                    Directory.CreateDirectory(Path.GetDirectoryName(file));
                    using (Stream content = entry.Open())
                    using (FileStream output = new FileStream(file,FileMode.CreateNew,FileAccess.Write,FileShare.None)) content.CopyTo(output);
                }
            }
        }
        if (!File.Exists(Path.Combine(root,"SHA256_MANIFEST.json")) || !File.Exists(Path.Combine(root,"Setup_ClipForge.cmd"))) throw new InvalidDataException("Installer payload incomplete.");
    }
    [STAThread]
    public static int Main(string[] args) {
        bool test = args.Length == 1 && args[0] == "--self-test";
        string root = null;
        bool created = false;
        try {
            if (test) root=Path.Combine(Path.GetTempPath(),"clipforge-installer-test-"+Guid.NewGuid().ToString("N"));
            else {
                if (MessageBox.Show("Install ClipForge's private desktop candidate into a new local folder? Setup checks Python 3.11 x64 and FFmpeg, and offers an explicit prerequisite installation prompt if needed. Setup downloads local dependencies and the Whisper model. Your existing projects and workspaces will not be overwritten.","ClipForge AI Setup",MessageBoxButtons.OKCancel,MessageBoxIcon.Information)!=DialogResult.OK) return 0;
                string parent=Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                if (String.IsNullOrEmpty(parent)) throw new IOException("Local application data directory unavailable.");
                root=Path.Combine(parent,"ClipForgeAI","installations","ClipForge-v206-"+Guid.NewGuid().ToString("N"));
            }
            if (Directory.Exists(root) || File.Exists(root)) throw new IOException("Installer folder already exists.");
            Directory.CreateDirectory(root);
            created = true;
            Extract(root);
            if (test) {
                using (Process check=Process.Start(new ProcessStartInfo("py.exe","-3.11 tools\\verify_release_manifest.py") { WorkingDirectory=root,UseShellExecute=false,CreateNoWindow=true })) {
                    if (!check.WaitForExit(30000)) {check.Kill();return 3;}
                    return check.ExitCode;
                }
            }
            Process.Start(new ProcessStartInfo(Path.Combine(root,"Setup_ClipForge.cmd")) { WorkingDirectory=root,UseShellExecute=true });
            MessageBox.Show("ClipForge files extracted to:\n"+root+"\nComplete the setup terminal. Then open ClipForge.exe in that folder.","ClipForge AI",MessageBoxButtons.OK,MessageBoxIcon.Information);
            return 0;
        } catch (Exception ex) {
            if (!test) MessageBox.Show(ex.Message,"ClipForge setup failed",MessageBoxButtons.OK,MessageBoxIcon.Error);
            return 1;
        } finally {
            // Delete only this isolated self-test folder, never a user's installation.
            if (test && created && root!=null && Directory.Exists(root)) {try {Directory.Delete(root,true);} catch (IOException) {} catch (UnauthorizedAccessException) {}}
        }
    }
}
