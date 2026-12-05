using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Windows.Forms;

[assembly: AssemblyTitle("GHOS 源网氢协同优化调度平台")]
[assembly: AssemblyDescription("该平台由刘博远主导开发")]
[assembly: AssemblyCompany("刘博远")]
[assembly: AssemblyProduct("GHOS")]
[assembly: AssemblyCopyright("该平台由刘博远主导开发")]
[assembly: AssemblyVersion("2026.10.11.1")]
[assembly: AssemblyFileVersion("2026.10.11.1")]

internal static class Bootstrap {
    static string UserRoot;
    static Form Window;
    static Label Status;
    static ProgressBar Progress;
    static bool Quiet;
    static volatile bool CancelRequested;
    static string CurrentStage;
    static string SelectWorkingFolder(string failed, Exception error) {
        MessageBox.Show("工作目录不可写\n"+failed+"\n请选择其他文件夹\n不会迁移或覆盖旧数据",
            "GHOS",MessageBoxButtons.OK,MessageBoxIcon.Information);
        using(var picker=new FolderBrowserDialog()) {
            picker.Description="选择用于保存 GHOS 运行环境与数据的文件夹";
            picker.SelectedPath=Path.GetDirectoryName(Assembly.GetExecutingAssembly().Location);
            picker.ShowNewFolderButton=true;
            return picker.ShowDialog()==DialogResult.OK ? picker.SelectedPath : null;
        }
    }
    static void CheckCancelled() { if(CancelRequested) throw new OperationCanceledException(); }
    static void Update(string message, int done, int total) {
        if (Quiet || Window == null || Window.IsDisposed) return;
        Window.BeginInvoke((Action)delegate {
            Status.Text = message;
            Progress.Style = total > 0 ? ProgressBarStyle.Continuous : ProgressBarStyle.Marquee;
            if (total > 0) { Progress.Maximum = total; Progress.Value = Math.Min(done,total); }
        });
    }
    static string Hash(Stream stream) {
        using (SHA256 sha = SHA256.Create()) {
            return BitConverter.ToString(sha.ComputeHash(stream)).Replace("-","").ToLowerInvariant();
        }
    }
    static string SafePath(string parent, string relative) {
        string prefix = Path.GetFullPath(parent).TrimEnd(Path.DirectorySeparatorChar) + Path.DirectorySeparatorChar;
        string target = Path.GetFullPath(Path.Combine(parent,relative.Replace('/',Path.DirectorySeparatorChar)));
        if (!target.StartsWith(prefix,StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("运行包包含无效路径");
        // Extended Win32 paths retain the same ACL checks while supporting deep dependency trees.
        if(target.StartsWith(@"\\?\")) return target;
        if(target.StartsWith(@"\\")) return @"\\?\UNC\"+target.Substring(2);
        return @"\\?\"+target;
    }
    static Dictionary<string,string> ExpectedFiles() {
        var expected = new Dictionary<string,string>(StringComparer.OrdinalIgnoreCase);
        using (var reader = new StreamReader(Assembly.GetExecutingAssembly().GetManifestResourceStream("GHOS.files.tsv"),Encoding.UTF8)) {
            string line;
            while ((line=reader.ReadLine()) != null) {
                int split=line.IndexOf('\t');
                if(split <= 0) throw new InvalidDataException("运行包清单无效");
                expected.Add(line.Substring(split+1),line.Substring(0,split));
            }
        }
        return expected;
    }
    static bool Verify(string root, Dictionary<string,string> expected) {
        int index=0;
        foreach(var item in expected) {
            CheckCancelled();
            string file=SafePath(root,item.Key);
            if(!File.Exists(file) || (File.GetAttributes(file)&FileAttributes.ReparsePoint)!=0) return false;
            using(var input=File.OpenRead(file)) {
                if(Hash(input)!=item.Value) return false;
            }
            index++;
            if(index%32==0 || index==expected.Count) Update("检查运行环境",index,expected.Count);
        }
        return true;
    }
    static string Prepare() {
        string parent=Path.Combine(UserRoot,"runtime");
        Directory.CreateDirectory(parent);
        string target=Path.Combine(parent,PayloadInfo.Sha256.Substring(0,16));
        var expected=ExpectedFiles();
        if(Directory.Exists(target) && Verify(target,expected)) return target;
        // Never overwrite an existing modified directory or touch the data directory.
        if(Directory.Exists(target)) target += "-"+Guid.NewGuid().ToString("N").Substring(0,8);
        string stage=Path.Combine(parent,"stage-"+Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(stage);
        CurrentStage=stage;
        Update("检查内置运行包",0,0);
        using(Stream stream=Assembly.GetExecutingAssembly().GetManifestResourceStream("GHOS.payload.zip")) {
            if(Hash(stream)!=PayloadInfo.Sha256) throw new InvalidDataException("内置运行包校验失败");
            stream.Position=0;
            using(var archive=new ZipArchive(stream,ZipArchiveMode.Read,false)) {
                int done=0;
                foreach(var entry in archive.Entries) {
                    CheckCancelled();
                    string file=SafePath(stage,entry.FullName);
                    if(entry.FullName.EndsWith("/")) { Directory.CreateDirectory(file); continue; }
                    Directory.CreateDirectory(Path.GetDirectoryName(file));
                    using(var input=entry.Open())
                    using(var output=new FileStream(file,FileMode.CreateNew,FileAccess.Write)) input.CopyTo(output);
                    done++;
                    if(done%24==0 || done==expected.Count) Update("准备运行环境",done,expected.Count);
                }
            }
        }
        if(!Verify(stage,expected)) throw new InvalidDataException("运行环境文件校验失败");
        CheckCancelled();
        try { Directory.Move(stage,target); }
        catch(IOException) {
            if(!Directory.Exists(target) || !Verify(target,expected)) throw;
            // Only this instance's generated staging tree is removed.
            Directory.Delete(@"\\?\"+stage,true);
        }
        return target;
    }
    static string Quote(string value) {
        var result=new StringBuilder("\"");
        int slashes=0;
        foreach(char c in value) {
            if(c=='\\') { slashes++; continue; }
            if(c=='\"') { result.Append('\\',slashes*2+1); result.Append(c); }
            else { result.Append('\\',slashes); result.Append(c); }
            slashes=0;
        }
        result.Append('\\',slashes*2);
        result.Append('\"');
        return result.ToString();
    }
    static int ReportFailure(Exception error) {
        string log=string.IsNullOrEmpty(UserRoot) ? null : Path.Combine(UserRoot,"bootstrap.log");
        bool recorded=false;
        try {
            if(log!=null) {
                File.AppendAllText(log,DateTime.UtcNow.ToString("o")+" "+error.ToString()+Environment.NewLine,Encoding.UTF8);
                recorded=true;
            }
        }
        catch(IOException) { }
        catch(UnauthorizedAccessException) { }
        if(!Quiet) MessageBox.Show("启动失败\n"+error.Message+
            (recorded ? "\n日志位置\n"+log : "\n请选择可写文件夹保存平台运行环境与数据"),
            "GHOS",MessageBoxButtons.OK,MessageBoxIcon.Error);
        return 1;
    }
    static int Run(string[] args) {
        try {
            string root=Prepare();
            CheckCancelled();
            Update("正在启动平台",0,0);
            var parts=new List<string>();
            foreach(string argument in args) parts.Add(Quote(argument));
            var info=new ProcessStartInfo(Path.Combine(root,"GHOS.exe"),string.Join(" ",parts.ToArray()));
            info.WorkingDirectory=root; info.UseShellExecute=false; info.CreateNoWindow=true;
            // One selected location for wrapper and child; never inherit an unrelated source data path.
            info.EnvironmentVariables["HGP_DATA_DIR"]=Path.Combine(UserRoot,"var");
            using(var child=Process.Start(info)) {
                if(!Quiet) Window.BeginInvoke((Action)delegate { Window.Hide(); });
                child.WaitForExit();
                return child.ExitCode;
            }
        }
        catch(OperationCanceledException) {
            if(CurrentStage!=null && Directory.Exists(CurrentStage)) {
                string parent=Path.GetFullPath(Path.Combine(UserRoot,"runtime"))+Path.DirectorySeparatorChar;
                if(Path.GetFullPath(CurrentStage).StartsWith(parent,StringComparison.OrdinalIgnoreCase) &&
                   Path.GetFileName(CurrentStage).StartsWith("stage-",StringComparison.Ordinal) &&
                   (File.GetAttributes(CurrentStage)&FileAttributes.ReparsePoint)==0)
                    Directory.Delete(@"\\?\"+CurrentStage,true);
            }
            return 0;
        }
        catch(Exception error) {
            return ReportFailure(error);
        }
    }
    [STAThread] public static int Main(string[] args) {
        // Per-application long-path support; no machine registry or security settings change.
        AppContext.SetSwitch("Switch.System.IO.UseLegacyPathHandling",false);
        AppContext.SetSwitch("Switch.System.IO.BlockLongPaths",false);
        Quiet=Array.IndexOf(args,"--headless")>=0 || Array.IndexOf(args,"--self-test-report")>=0;
        try {
            string[] forwarded;
            string preferred=StartupPaths.Parse(Assembly.GetExecutingAssembly().Location,args,out forwarded);
            UserRoot=StartupPaths.Resolve(preferred,!Quiet,SelectWorkingFolder,StartupPaths.Validate);
            args=forwarded;
        }
        catch(OperationCanceledException) { return 0; }
        catch(Exception error) { return ReportFailure(error); }
        if(Quiet) return Run(args);
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Window=new Form();
        Window.Text="GHOS"; Window.ClientSize=new Size(480,232); Window.StartPosition=FormStartPosition.CenterScreen;
        Window.BackColor=Color.FromArgb(247,249,248); Window.FormBorderStyle=FormBorderStyle.FixedDialog;
        Window.MaximizeBox=false; Window.MinimizeBox=false;
        var title=new Label(); title.Text="GHOS"; title.Font=new Font("Microsoft YaHei UI",21,FontStyle.Bold);
        title.ForeColor=Color.FromArgb(37,42,48); title.Location=new Point(28,20); title.Size=new Size(424,42);
        Status=new Label(); Status.Text="正在准备运行环境"; Status.Font=new Font("Microsoft YaHei UI",12);
        Status.ForeColor=Color.FromArgb(37,42,48); Status.Location=new Point(28,76); Status.Size=new Size(424,28);
        Progress=new ProgressBar(); Progress.Location=new Point(28,128); Progress.Size=new Size(424,16);
        Progress.Style=ProgressBarStyle.Marquee; Window.Controls.Add(title); Window.Controls.Add(Status); Window.Controls.Add(Progress);
        var cancel=new Button(); cancel.Text="取消"; cancel.Font=new Font("Microsoft YaHei UI",11);
        cancel.Location=new Point(350,172); cancel.Size=new Size(102,38); cancel.FlatStyle=FlatStyle.Flat;
        cancel.Click += delegate { CancelRequested=true; cancel.Enabled=false; Status.Text="正在取消"; };
        Window.Controls.Add(cancel);
        int exit=1; bool completed=false;
        Window.FormClosing += delegate(object sender,FormClosingEventArgs e) {
            if(!completed) { CancelRequested=true; cancel.Enabled=false; Status.Text="正在取消"; e.Cancel=true; }
        };
        Window.Shown += delegate {
            var worker=new Thread(delegate() {
                exit=Run(args); completed=true;
                Window.BeginInvoke((Action)delegate { Window.Close(); });
            });
            worker.IsBackground=true; worker.Start();
        };
        Application.Run(Window);
        return exit;
    }
}
