using System;
using System.IO;

// Run from a task-specific test directory, never from the formal platform data directory.
internal static class StartupPathTests {
    static int passed;
    static void Check(bool value,string label) {
        if(!value) throw new Exception("FAILED: "+label);
        passed++;Console.WriteLine("PASS "+label);
    }
    static bool Throws<T>(Action action) where T:Exception {
        try { action();return false; } catch(T) { return true; }
    }
    static int Main(string[] args) {
        string root=Path.GetFullPath(args[0]);
        Directory.CreateDirectory(root);
        string executable=Path.Combine(root,"exe-folder","GHOS.exe");
        string[] forwarded;
        Check(StartupPaths.Parse(executable,new string[]{},out forwarded)==Path.Combine(root,"exe-folder","GHOS-data"),"default beside actual EXE");
        Check(StartupPaths.Parse(executable,new string[]{"--work-dir",root,"--headless"},out forwarded)==root && forwarded.Length==1 && forwarded[0]=="--headless","explicit root stripped before child");
        Check(StartupPaths.Parse(executable,new string[]{"--work-dir="+root},out forwarded)==root,"equals argument");
        Check(Throws<ArgumentException>(delegate { StartupPaths.Parse(executable,new string[]{"--work-dir"},out forwarded); }),"missing root rejected");
        Check(Throws<ArgumentException>(delegate { StartupPaths.Parse(executable,new string[]{"--work-dir",root,"--work-dir",root},out forwarded); }),"duplicate root rejected");
        StartupPaths.Parse(executable,new string[]{"--data-dir","relative-state","--self-test-report","report.json"},out forwarded);
        Check(Path.IsPathRooted(forwarded[1]) && Path.IsPathRooted(forwarded[3]),"child paths anchored before changing cwd");
        string validated=Path.Combine(root,"validated");
        StartupPaths.Validate(validated);
        Check(Directory.Exists(Path.Combine(validated,"var")) && Directory.Exists(Path.Combine(validated,"runtime")) && Directory.GetFiles(validated,".ghos-write-probe-*",SearchOption.AllDirectories).Length==0,"all writable directories probed with no leftovers");
        string preserved=Path.Combine(validated,"var","existing-record.txt");
        File.WriteAllText(preserved,"preserved");
        StartupPaths.Validate(validated);
        Check(File.ReadAllText(preserved)=="preserved","existing data untouched");
        string denied=Path.Combine(root,"denied");
        int attempts=0,choices=0;
        string selected=StartupPaths.Resolve(denied,true,delegate(string path,Exception error) { choices++;return root; },delegate(string path) { attempts++;if(path==denied) throw new UnauthorizedAccessException("simulated denial"); });
        Check(selected==Path.Combine(root,"GHOS-data") && attempts==2 && choices==1,"permission failure requires explicit folder choice");
        Check(Throws<OperationCanceledException>(delegate { StartupPaths.Resolve(denied,true,delegate { return null; },delegate { throw new IOException(); }); }),"cancel does not silently redirect");
        choices=0;
        Check(Throws<UnauthorizedAccessException>(delegate { StartupPaths.Resolve(denied,false,delegate { choices++;return root; },delegate { throw new UnauthorizedAccessException(); }); }) && choices==0,"headless failure never opens dialog or bypasses access");
        Check(Throws<FormatException>(delegate { StartupPaths.Resolve(denied,true,delegate { return root; },delegate { throw new FormatException(); }); }),"unrelated errors not hidden");
        string blocked=Path.Combine(root,"file-not-directory");File.WriteAllText(blocked,"keep");
        Check(Throws<IOException>(delegate { StartupPaths.Validate(blocked); }) && File.ReadAllText(blocked)=="keep","file collision not overwritten");
        Console.WriteLine("TESTS_PASSED="+passed);
        return 0;
    }
}
