// 原生XML导出桥：正常加载原安装DLL，只调用已实证的DRVOUT公开导出。
// 父进程持有双锁、定位事务、源原件保护及超时；本进程不求解、不操作GUI、不释放锁。
using System;
using System.IO;
using System.Text;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;
using Microsoft.Win32;

internal static class XmlExportWorker {
    const string DllSha="4344c48dbce6344db663cb65db4e783f47546d48481d1f02912637fb156b51b3";
    const string RegistryPath=@"Software\Intergraph CAS\CAESAR II\11.00\Settings";
    static readonly string[] LeaseFields={"token","job","operation","root_lock","job_lock","created_at"};
    static readonly JavaScriptSerializer Json=new JavaScriptSerializer{MaxJsonLength=4*1024*1024,RecursionLimit=40};
    static readonly List<Dictionary<string,object>> Stages=new List<Dictionary<string,object>>();
    static Dictionary<string,object> request,lease,result;
    static string root,job,sourceJob,contextPath,contextSha,input,output,cfg,units,dll,resultPath,install;
    static FileStream resultStream;
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)] static extern IntPtr LoadLibraryW(string path);
    [DllImport("kernel32.dll",CharSet=CharSet.Ansi,SetLastError=true)] static extern IntPtr GetProcAddress(IntPtr module,string name);
    [UnmanagedFunctionPointer(CallingConvention.StdCall)] delegate void Driver(IntPtr a,IntPtr b,IntPtr c,IntPtr d,IntPtr e,IntPtr f,IntPtr g,IntPtr h,IntPtr i,IntPtr j);

    static void Need(bool value,string message){if(!value)throw new InvalidOperationException(message);}
    static string Text(Dictionary<string,object> value,string key){object item;Need(value.TryGetValue(key,out item)&&item is string,"Missing string field: "+key);return (string)item;}
    static Dictionary<string,object> Object(Dictionary<string,object> value,string key){object item;Need(value.TryGetValue(key,out item)&&item is Dictionary<string,object>,"Missing object field: "+key);return (Dictionary<string,object>)item;}
    static string Full(string path){
        Need(!String.IsNullOrWhiteSpace(path)&&Path.IsPathRooted(path)&&Path.GetPathRoot(path).Length>=3&&Path.GetPathRoot(path).Replace('/','\\').EndsWith("\\",StringComparison.Ordinal),"An absolute path is required.");
        foreach(string part in path.Replace('/','\\').Split('\\'))Need(part!="."&&part!="..","Path traversal is not allowed.");
        string full=Path.GetFullPath(path);return full.Length>Path.GetPathRoot(full).Length?full.TrimEnd('\\'):full;
    }
    static bool Same(string a,string b){return a.Equals(b,StringComparison.OrdinalIgnoreCase);}
    static bool Within(string path,string directory){return Same(path,directory)||path.StartsWith(directory.TrimEnd('\\')+"\\",StringComparison.OrdinalIgnoreCase);}
    static void Real(string path,bool directory){
        Need(directory?Directory.Exists(path):File.Exists(path),"Required real path does not exist: "+path);
        for(string current=path;!String.IsNullOrEmpty(current);current=Path.GetDirectoryName(current))Need((File.GetAttributes(current)&FileAttributes.ReparsePoint)==0,"Links and junctions are not allowed: "+current);
    }
    static void NewFile(string path){Real(Path.GetDirectoryName(path),true);Need(!File.Exists(path)&&!Directory.Exists(path),"Output/result must be new; existing files cannot be overwritten: "+path);}
    static string Hash(string path){using(var file=new FileStream(path,FileMode.Open,FileAccess.Read,FileShare.ReadWrite|FileShare.Delete))using(var hash=SHA256.Create())return BitConverter.ToString(hash.ComputeHash(file)).Replace("-","").ToLowerInvariant();}
    static Dictionary<string,object> Fingerprint(string path){if(!File.Exists(path))return new Dictionary<string,object>{{"exists",false}};Real(path,false);var info=new FileInfo(path);return new Dictionary<string,object>{{"exists",true},{"source",Full(path)},{"bytes",info.Length},{"mtime_utc",info.LastWriteTimeUtc.ToString("o")},{"sha256",Hash(path)}};}
    static Dictionary<string,object> ReadJson(string path,int limit){Real(path,false);Need(new FileInfo(path).Length<=limit,"JSON exceeds validated size.");var value=Json.Deserialize<Dictionary<string,object>>(File.ReadAllText(path,Encoding.UTF8));Need(value!=null,"JSON object required.");return value;}
    static void CheckLease(){
        Need(lease!=null,"Complete native_operations lease is required.");foreach(string field in LeaseFields)Need(!String.IsNullOrWhiteSpace(Text(lease,field)),"Incomplete lease.");
        string leaseJob=Full(Text(lease,"job"));Real(leaseJob,true);Need(Same(sourceJob,leaseJob),"source_job must equal lease.job.");Need(Within(job,sourceJob)&&!Same(job,sourceJob),"Export view must be an isolated child of source_job.");
        string rootLock=Full(Text(lease,"root_lock")),jobLock=Full(Text(lease,"job_lock"));
        Need(Same(rootLock,Path.Combine(root,"native-operation.lock")),"Software lock does not match parent_root.");Need(Same(jobLock,Path.Combine(sourceJob,"native-operation.lock"))&&!Same(rootLock,jobLock),"Job lock path is invalid.");
        foreach(string path in new[]{rootLock,jobLock}){var actual=ReadJson(path,16384);foreach(string field in LeaseFields)Need(Text(actual,field)==Text(lease,field),"Native lock ownership changed: "+field);}
    }
    static Dictionary<string,object> ReadContext(){
        Real(contextPath,false);Need(Hash(contextPath)==contextSha,"Parent context file changed during export.");var context=ReadJson(contextPath,1024*1024);
        Need(Text(context,"schema")=="caesar-native-job-context/1"&&Text(context,"status")=="active","An active native job context is required.");
        Need(Text(context,"registry_hive")=="HKEY_CURRENT_USER"&&Text(context,"registry_key")==RegistryPath,"Unexpected context registry scope.");
        Need(Same(Full(Text(context,"job_directory")),job)&&Text(context,"stem")=="MODEL","Context does not target the export view MODEL.");
        object recovery;Need(context.TryGetValue("manual_recovery_required",out recovery)&&recovery is bool&&!(bool)recovery,"Context requires manual recovery.");var owner=Object(context,"lease");foreach(string field in LeaseFields)Need(Text(owner,field)==Text(lease,field),"Context lease ownership differs: "+field);
        var values=Object(context,"installed_values");var data=Object(values,"Default Data Path");var name=Object(values,"JobName");string directory=Text(data,"value");
        Need(directory.EndsWith("\\",StringComparison.Ordinal)&&Same(Full(directory),job)&&Text(name,"value")=="MODEL","Installed context values do not point to the export view.");
        foreach(var item in new[]{data,name}){object kind;Need(item.TryGetValue("type",out kind)&&kind is int&&((int)kind==1||(int)kind==2),"Context value must retain a native string registry type.");}
        return context;
    }
    static void CheckContext(){
        CheckLease();var context=ReadContext();var installed=Object(context,"installed_values");
        using(var hive=RegistryKey.OpenBaseKey(RegistryHive.CurrentUser,RegistryView.Registry32))using(var key=hive.OpenSubKey(RegistryPath,false)){
            Need(key!=null,"Native application settings unavailable.");foreach(string name in new[]{"Default Data Path","JobName"}){var expected=Object(installed,name);object actual=key.GetValue(name,null,RegistryValueOptions.DoNotExpandEnvironmentNames);Need(actual is string&&(string)actual==Text(expected,"value")&&(int)key.GetValueKind(name)==(int)expected["type"],"Registry context is no longer bound to the export view: "+name);}
        }
    }
    static string Basename(string value){
        Need(!String.IsNullOrWhiteSpace(value)&&value.Length<=128&&Regex.IsMatch(value,@"^[A-Za-z0-9][A-Za-z0-9_.-]*$")&&!value.EndsWith(".",StringComparison.Ordinal)&&value!="."&&value!=".."&&Path.GetFileName(value)==value,"units_file must be a strict basename.");
        string stem=value.Split('.')[0];Need(!Regex.IsMatch(stem,@"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$",RegexOptions.IgnoreCase),"Reserved units filename.");Need(!Same(value,"Caesar.cfg")&&!Same(value,"MODEL._P"),"Units file cannot alias another native input.");return value;
    }
    static void CheckInputs(){
        foreach(string path in new[]{input,cfg,units,dll})Real(path,false);
        Need(new FileInfo(input).Length>0,"Copied native _P is empty.");Need(Hash(input)==Text(request,"input_sha256"),"Copied _P SHA256 mismatch.");Need(Hash(cfg)==Text(request,"cfg_sha256"),"Copied Caesar.cfg SHA256 mismatch.");Need(Hash(units)==Text(request,"units_sha256"),"Copied units file SHA256 mismatch.");Need(Hash(dll)==DllSha,"Unvalidated StressIsoProject.dll build.");
        Need(new FileInfo(cfg).Length>0&&new FileInfo(cfg).Length<=1024*1024&&new FileInfo(units).Length>0&&new FileInfo(units).Length<=1024*1024,"Local cfg/units file exceeds its validated bound.");
        CheckUnitReference();
    }
    static void CheckUnitReference(){
        Need(new FileInfo(cfg).Length>0&&new FileInfo(cfg).Length<=1024*1024,"Local Caesar.cfg exceeds its validated bound.");
        string text=File.ReadAllText(cfg,Encoding.GetEncoding(1252));var matches=Regex.Matches(text,@"(?im)^\s*UNITS_FILE_NAME\s*=\s*(\S+)\s+124\s+[-+0-9.EeDd]+\s*$");
        Need(matches.Count==1&&Same(matches[0].Groups[1].Value,Path.GetFileName(units)),"Local CFG UNITS_FILE_NAME does not identify the supplied copied units file.");
    }
    static IntPtr Allocate(int bytes,List<IntPtr> allocations){IntPtr pointer=Marshal.AllocHGlobal(bytes);allocations.Add(pointer);Marshal.Copy(new byte[bytes],0,pointer,bytes);return pointer;}
    static IntPtr Wide(string value,List<IntPtr> allocations){Need(value!=null&&value.Length<260&&value.IndexOf('\0')<0,"Native path must fit 260 UTF-16 code units including NUL.");IntPtr pointer=Allocate(520,allocations);var chars=new char[260];value.CopyTo(0,chars,0,value.Length);Marshal.Copy(chars,0,pointer,260);return pointer;}
    static IntPtr Integers(int count,int value,List<IntPtr> allocations){Need(count>0&&count<=1146,"Native integer array exceeds verified size.");IntPtr pointer=Allocate(count*4,allocations);var values=new int[count];for(int index=0;index<count;index++)values[index]=value;Marshal.Copy(values,0,pointer,count);return pointer;}
    static IntPtr[] Buffers(string inputPath,string outputPath,List<IntPtr> allocations){
        // 精确保留厂商调用值；第9参数不解释为单位，也不向原生代码传入猜测的内存/初始化对象。
        return new[]{Wide(inputPath,allocations),Wide(outputPath,allocations),Integers(1,0,allocations),Integers(1,0,allocations),Integers(1146,1,allocations),Integers(8,1,allocations),Integers(1,2,allocations),Integers(1,1,allocations),Integers(1,0,allocations),Integers(1,0,allocations)};
    }
    static string ReadWide(IntPtr pointer){var chars=new char[260];Marshal.Copy(pointer,chars,0,260);int end=Array.IndexOf(chars,'\0');Need(end>=0,"Native path buffer lost its NUL terminator.");return new string(chars,0,end);}
    static List<FileStream> FreezeOriginalDll(){
        // 实测单位loader会RW打开隔离副本；P/cfg/unit仅做前后SHA核验，不加拒写句柄。
        // 原始源文件仍由父进程全程保护；这里只冻结已固定SHA的安装DLL。
        return new List<FileStream>{new FileStream(dll,FileMode.Open,FileAccess.Read,FileShare.Read)};
    }
    static void Checkpoint(){if(resultStream==null)return;byte[] data=new UTF8Encoding(false).GetBytes(Json.Serialize(result));resultStream.Position=0;resultStream.SetLength(0);resultStream.Write(data,0,data.Length);resultStream.Flush(true);}
    static void Stage(string name){result["stage"]=name;Stages.Add(new Dictionary<string,object>{{"stage",name},{"utc",DateTime.UtcNow.ToString("o")}});result["stages"]=Stages;Checkpoint();}
    [STAThread] public static int Main(string[] args){
        result=new Dictionary<string,object>{{"schema","caesar-native-xml-export-worker/1"},{"status","not_started"},{"success",false},{"gui_input_used",false},{"ui_input_used",false},{"gui_fallback_used",false},{"solver_invoked",false},{"vendor_code_loaded",false},{"native_export_invoked",false},{"xml_semantics_verified",false},{"source_guard_owned_by_parent",true},{"export_status",null},{"bitness",IntPtr.Size*8}};
        var allocations=new List<IntPtr>();var frozen=new List<FileStream>();bool inspectFinal=false;int exit=1;
        try{
            Need(args.Length==1,"Expected one request JSON path.");string requestPath=Full(args[0]);request=ReadJson(requestPath,4*1024*1024);Need(Text(request,"schema")=="caesar-native-xml-export-request/1","Unsupported XML export request schema.");
            root=Full(Text(request,"parent_root"));job=Full(Text(request,"job_directory"));sourceJob=Full(Text(request,"source_job"));Real(root,true);Real(job,true);Real(sourceJob,true);Need(Within(requestPath,job),"Request must be within the export view.");
            output=Full(Text(request,"output_file"));Need(Same(Path.GetDirectoryName(output),job)&&Same(Path.GetFileName(output),"MODEL_OUTPUT.xml"),"XML output must be export-view/MODEL_OUTPUT.xml.");NewFile(output);
            string report=Full(Text(request,"result_file"));Need(Same(Path.GetDirectoryName(report),job)&&Same(Path.GetExtension(report),".json")&&!Same(report,requestPath),"Result must be a separate JSON in the export view.");NewFile(report);resultPath=report;
            result["parent_root"]=root;result["job_directory"]=job;result["source_job"]=sourceJob;result["output_file"]=output;result["result_file"]=report;lease=Object(request,"lease");CheckLease();result["lease_token"]=Text(lease,"token");Need(IntPtr.Size==4,"Native XML export requires an x86 .NET Framework host.");
            input=Path.Combine(job,"MODEL._P");cfg=Path.Combine(job,"Caesar.cfg");units=Path.Combine(job,Basename(Text(request,"units_file")));Need(input.Length<260&&output.Length<260,"Native paths exceed the verified 260 UTF-16 buffer.");
            contextPath=Full(Text(request,"context_file"));Need(Within(contextPath,sourceJob),"Context file must be within source_job.");Real(contextPath,false);contextSha=Hash(contextPath);ReadContext();
            install=Full(Text(request,"install_directory"));Real(install,true);dll=Path.Combine(install,"StressIsoProject.dll");
            // 先拒绝错误输入和版本。隔离P/cfg/unit允许厂商原有RW打开方式，原件由父进程拒写保护。
            foreach(string path in new[]{input,cfg,units})Real(path,false);
            Need(Hash(input)==Text(request,"input_sha256"),"Copied _P SHA256 mismatch.");Need(Hash(cfg)==Text(request,"cfg_sha256"),"Copied Caesar.cfg SHA256 mismatch.");Need(Hash(units)==Text(request,"units_sha256"),"Copied units file SHA256 mismatch.");
            CheckUnitReference();
            Real(dll,false);frozen.AddRange(FreezeOriginalDll());CheckInputs();CheckContext();result["copied_inputs_allow_native_rw_open"]=true;
            result["input_before"]=Fingerprint(input);result["cfg_before"]=Fingerprint(cfg);result["units_before"]=Fingerprint(units);result["dll"]=Fingerprint(dll);result["context_file"]=contextPath;result["context_sha256"]=contextSha;
            inspectFinal=true;Directory.SetCurrentDirectory(job);Environment.SetEnvironmentVariable("PATH",install+";"+Environment.GetEnvironmentVariable("PATH"));
            IntPtr[] slots=Buffers(input,output,allocations);result["native_buffer_bytes"]=new[]{520,520,4,4,4584,32,4,4,4,4};result["native_scalar_initial_values"]=new[]{2,1,0,0};
            resultStream=new FileStream(resultPath,FileMode.CreateNew,FileAccess.Write,FileShare.Read);Stage("before_dll");CheckInputs();CheckContext();NewFile(output);
            result["vendor_code_loaded"]=true;IntPtr module=LoadLibraryW(dll);Need(module!=IntPtr.Zero,"Normal LoadLibrary failed: "+Marshal.GetLastWin32Error());Stage("after_dll");
            IntPtr address=GetProcAddress(module,"_DRVOUT@40");string entry="_DRVOUT@40";if(address==IntPtr.Zero){address=GetProcAddress(module,"DRVOUT");entry="DRVOUT";}Need(address!=IntPtr.Zero,"Verified DRVOUT export is unavailable.");result["entry_point"]=entry;
            Driver driver=(Driver)Marshal.GetDelegateForFunctionPointer(address,typeof(Driver));CheckInputs();CheckContext();NewFile(output);Stage("before_drvout");result["native_export_invoked"]=true;Checkpoint();
            driver(slots[0],slots[1],slots[2],slots[3],slots[4],slots[5],slots[6],slots[7],slots[8],slots[9]);
            result["export_status"]=Marshal.ReadInt32(slots[9]);result["export_status_meaning"]="uninterpreted_native_status";result["input_buffer_after"]=ReadWide(slots[0]);result["output_buffer_after"]=ReadWide(slots[1]);Stage("after_drvout");
            Need(Same(Full((string)result["input_buffer_after"]),input)&&Same(Full((string)result["output_buffer_after"]),output),"Native path buffers changed outside the declared files.");CheckInputs();CheckContext();Real(output,false);var xml=Fingerprint(output);Need((long)xml["bytes"]>0,"Native export did not produce a nonempty XML file.");
            result["xml"]=xml;result["xml_sha256"]=xml["sha256"];result["xml_bytes"]=xml["bytes"];result["success"]=true;result["status"]="native_xml_exported";exit=0;Stage("returned");
        }catch(Exception error){result["error"]=error.ToString();result["status"]="native_xml_export_failed";}
        finally{
            if(inspectFinal){try{CheckInputs();CheckContext();result["input_after"]=Fingerprint(input);result["cfg_after"]=Fingerprint(cfg);result["units_after"]=Fingerprint(units);result["copied_inputs_unchanged"]=true;}catch(Exception error){result["final_guard_error"]=error.ToString();exit=1;}}
            foreach(IntPtr pointer in allocations)Marshal.FreeHGlobal(pointer);foreach(FileStream file in frozen)file.Dispose();
            if(exit!=0){result["success"]=false;result["status"]="native_xml_export_failed";}
            try{if(resultStream!=null){Checkpoint();resultStream.Dispose();resultStream=null;}else if(resultPath!=null){using(var file=new FileStream(resultPath,FileMode.CreateNew,FileAccess.Write,FileShare.Read))using(var writer=new StreamWriter(file,new UTF8Encoding(false)))writer.Write(Json.Serialize(result));}}
            catch(Exception error){result["result_write_error"]=error.ToString();result["success"]=false;result["status"]="native_xml_export_failed";exit=1;}
            Console.WriteLine(Json.Serialize(result));
        }return exit;
    }
}
