using System;
using System.Collections.Generic;
using System.IO;

// Explicit portable storage policy. No ACL changes, privilege elevation or data migration.
internal static class StartupPaths {
    public static string Parse(string executable, string[] args, out string[] childArgs) {
        string selected=null;
        var forwarded=new List<string>();
        for(int i=0;i<args.Length;i++) {
            string value=null;
            if(args[i]=="--work-dir") {
                if(++i>=args.Length) throw new ArgumentException("--work-dir 后需要文件夹路径");
                value=args[i];
            } else if(args[i].StartsWith("--work-dir=",StringComparison.Ordinal)) {
                value=args[i].Substring(11);
            } else { forwarded.Add(args[i]); continue; }
            if(selected!=null || string.IsNullOrWhiteSpace(value))
                throw new ArgumentException("工作目录必须是一个非空文件夹路径");
            selected=Path.GetFullPath(value);
        }
        for(int i=0;i<forwarded.Count;i++) {
            if((forwarded[i]=="--data-dir" || forwarded[i]=="--self-test-report") && i+1<forwarded.Count) {
                forwarded[i+1]=Path.GetFullPath(forwarded[i+1]);
                i++;
            }
        }
        childArgs=forwarded.ToArray();
        return selected ?? Path.Combine(Path.GetDirectoryName(Path.GetFullPath(executable)),"GHOS-data");
    }
    public static void ProbeDirectory(string directory) {
        Directory.CreateDirectory(directory);
        if((File.GetAttributes(directory)&FileAttributes.ReparsePoint)!=0)
            throw new IOException("工作目录不能是链接目录");
        string probe=Path.Combine(directory,".ghos-write-probe-"+Guid.NewGuid().ToString("N"));
        bool created=false;
        try {
            using(var output=new FileStream(probe,FileMode.CreateNew,FileAccess.Write,FileShare.None)) {
                created=true;
                output.WriteByte(0);
            }
        } finally {
            // Only the unique file successfully created by this call may be removed.
            if(created) File.Delete(probe);
        }
    }
    public static void Validate(string root) {
        ProbeDirectory(root);
        ProbeDirectory(Path.Combine(root,"var"));
        ProbeDirectory(Path.Combine(root,"runtime"));
    }
    public static string Resolve(string preferred, bool interactive,
        Func<string,Exception,string> chooseFolder, Action<string> validate) {
        string current=Path.GetFullPath(preferred);
        while(true) {
            try { validate(current); return current; }
            catch(Exception error) {
                if(!(error is UnauthorizedAccessException) && !(error is IOException)) throw;
                if(!interactive) throw;
                string folder=chooseFolder(current,error);
                if(string.IsNullOrWhiteSpace(folder)) throw new OperationCanceledException();
                current=Path.Combine(Path.GetFullPath(folder),"GHOS-data");
            }
        }
    }
}
