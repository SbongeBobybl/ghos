"""Windows-native single EXE containing the verified frozen onedir payload."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import zipfile
ROOT=Path(__file__).resolve().parents[1]

def sha256(path):
    with path.open("rb") as stream:return hashlib.file_digest(stream,"sha256").hexdigest()

def private_entry(name):
    parts=name.lower().split("/")
    return (any(part=="var" or part.startswith(".venv") for part in parts)
        or name.lower().endswith((".sqlite",".sqlite3",".db",".env","device_config.json")))

def extract_verified_resources(executable, work):
    """Read PE/CLR resource bytes as data. Never load or execute an assembly."""
    data=executable.read_bytes()
    if data[:2]!=b"MZ":raise RuntimeError("Source is not a Windows executable")
    pe=struct.unpack_from("<I",data,0x3c)[0]
    if data[pe:pe+4]!=b"PE\0\0":raise RuntimeError("Invalid PE header")
    sections=struct.unpack_from("<H",data,pe+6)[0]
    optional_size=struct.unpack_from("<H",data,pe+20)[0]
    optional=pe+24
    magic=struct.unpack_from("<H",data,optional)[0]
    directories=optional+(112 if magic==0x20b else 96 if magic==0x10b else 0)
    if directories==optional:raise RuntimeError("Unsupported PE format")
    table=optional+optional_size
    def offset(rva,size):
        for i in range(sections):
            virtual_size,start,raw_size,raw=struct.unpack_from("<IIII",data,table+i*40+8)
            if start<=rva<start+max(virtual_size,raw_size):
                location=raw+rva-start
                if location<raw or location+size>raw+raw_size or location+size>len(data):break
                return location
        raise RuntimeError("Resource address outside executable")
    clr_rva,clr_size=struct.unpack_from("<II",data,directories+14*8)
    if clr_size<72:raise RuntimeError("CLR header missing")
    clr=offset(clr_rva,72)
    resources_rva,resources_size=struct.unpack_from("<II",data,clr+24)
    resources=offset(resources_rva,resources_size)
    block=data[resources:resources+resources_size]
    cursor=0;chunks=[]
    while cursor<len(block):
        if not any(block[cursor:]):break
        if cursor+4>len(block):raise RuntimeError("Truncated resource length")
        length=struct.unpack_from("<I",block,cursor)[0]
        if not length or cursor+4+length>len(block):raise RuntimeError("Invalid resource size")
        chunks.append(block[cursor+4:cursor+4+length])
        cursor=(cursor+4+length+7)&~7
    if len(chunks)!=2 or not chunks[0].startswith(b"PK\x03\x04"):
        raise RuntimeError("Expected GHOS ZIP and SHA256 listing resources")
    text=chunks[1].decode("utf-8")
    if not all(len(line.split("\t",1)[0])==64 and "\t" in line for line in text.splitlines()):
        raise RuntimeError("Invalid resource file listing")
    for name,content in zip(("GHOS.payload.zip","GHOS.files.tsv"),chunks):
        with (work/name).open("xb") as out:out.write(content)

def main():
    parser=argparse.ArgumentParser()
    source=parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--payload-dir")
    source.add_argument("--reuse-exe")
    parser.add_argument("--expected-exe-sha256")
    parser.add_argument("--work-dir",required=True)
    parser.add_argument("--output",required=True)
    args=parser.parse_args()
    work=Path(args.work_dir).resolve();work.mkdir(parents=True,exist_ok=True)
    output=Path(args.output).resolve();output.parent.mkdir(parents=True,exist_ok=True)
    archive=work/"GHOS.payload.zip";listing=work/"GHOS.files.tsv"
    compiler=Path(os.environ.get("WINDIR","C:/Windows"))/"Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    framework=compiler.parent
    if args.reuse_exe:
        old=Path(args.reuse_exe).resolve()
        if not args.expected_exe_sha256 or sha256(old)!=args.expected_exe_sha256.lower():
            raise RuntimeError("Verified source EXE SHA256 required for payload reuse")
        extract_verified_resources(old,work)
    else:
        payload=Path(args.payload_dir).resolve()
        files=sorted(path for path in payload.rglob("*") if path.is_file())
        if not (payload/"GHOS.exe").is_file():raise RuntimeError("Verified frozen payload missing")
        names=[p.relative_to(payload).as_posix() for p in files]
        if any(private_entry(n) for n in names):raise RuntimeError("Private state in payload")
        with zipfile.ZipFile(archive,"w",compression=zipfile.ZIP_DEFLATED,compresslevel=9) as out:
            for path,name in zip(files,names):out.write(path,name)
        listing.write_text("".join(sha256(path)+"\t"+name+"\n" for path,name in zip(files,names)),encoding="utf-8")
    expected={line.split("\t",1)[1]:line.split("\t",1)[0] for line in listing.read_text(encoding="utf-8").splitlines()}
    with zipfile.ZipFile(archive) as zipped:
        entries=zipped.infolist()
        names=[entry.filename for entry in entries]
        if len(set(names))!=len(names) or any(private_entry(n) for n in names):
            raise RuntimeError("Private state in payload or duplicate archive entry")
        if set(names)!=set(expected):raise RuntimeError("Payload listing mismatch")
        for name in names:
            if Path(name).is_absolute() or ".." in name.replace("\\","/").split("/"):
                raise RuntimeError("Unsafe payload path")
            with zipped.open(name) as entry:
                if hashlib.file_digest(entry,"sha256").hexdigest()!=expected[name]:
                    raise RuntimeError("Payload SHA256 mismatch: "+name)
        total_bytes=sum(entry.file_size for entry in entries)
    digest=sha256(archive)
    generated=work/"PayloadInfo.cs"
    generated.write_text('internal static class PayloadInfo { public const string Sha256 = "'+digest+'"; }',encoding="utf-8")
    command=[str(compiler),"/nologo","/target:winexe","/platform:x64","/optimize+","/utf8output",
        "/out:"+str(output),"/resource:"+str(archive)+",GHOS.payload.zip",
        "/resource:"+str(listing)+",GHOS.files.tsv",
        "/reference:System.Windows.Forms.dll","/reference:System.Drawing.dll",
        "/reference:"+str(framework/"System.IO.Compression.dll"),
        "/reference:"+str(framework/"System.IO.Compression.FileSystem.dll"),
        str(ROOT/"packaging/Bootstrap.cs"),str(ROOT/"packaging/StartupPaths.cs"),str(generated)]
    subprocess.run(command,check=True)
    proof={"exe_sha256":sha256(output),"exe_bytes":output.stat().st_size,
        "payload_sha256":digest,"payload_files":len(names),"payload_bytes":total_bytes,
        "bootstrap_source_sha256":sha256(ROOT/"packaging/Bootstrap.cs"),
        "startup_paths_source_sha256":sha256(ROOT/"packaging/StartupPaths.cs"),
        "reused_payload":bool(args.reuse_exe),"private_state_included":False}
    (work/"native-bundle-proof.json").write_text(json.dumps(proof,indent=2),encoding="utf-8")
    print(json.dumps(proof),flush=True)
    return 0

if __name__=="__main__":raise SystemExit(main())
