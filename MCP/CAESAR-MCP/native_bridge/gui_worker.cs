// UIA客户端；只操作父进程为新副本创建并登记的GUI会话。
// 不启动厂商程序，不写注册表，不释放双锁，不使用私有消息，不把UI动作当作求解完成。
using System;
using System.IO;
using System.Text;
using System.Linq;
using System.Diagnostics;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Security.Cryptography;
using System.Runtime.InteropServices;
using System.Web.Script.Serialization;
using System.Windows.Automation;
using Microsoft.Win32;

internal static class GuiWorker {
    static readonly JavaScriptSerializer Json=new JavaScriptSerializer{MaxJsonLength=4*1024*1024,RecursionLimit=40};
    static readonly string[] LeaseFields={"token","job","operation","root_lock","job_lock","created_at"};
    static readonly Dictionary<string,string> Pins=new Dictionary<string,string>(StringComparer.OrdinalIgnoreCase){
        {"c2.exe","56b699d9282939a934ff61fd3ceee10be7f0e999636b969447127d8c863e4286"},
        {"prepip.exe","e7221b7875c5bc06128e5556562031d1688c99246212c4b1bfebde1f73e467a1"},
        {"slceditor.exe","f6a26df3985bbd2f1de721f4566d6939c578cc050eb014f82e53baf0b1ba674d"},
        {"outp02.exe","4670d7d5fdddfc791532f6b817281ab1346314a3738fc5490f2b96e5d5aaa099"}
    };
    static string job,parentRoot,sourceJob,install,modelBase,resultPath,sessionPath,sessionHash;
    static Dictionary<string,object> request,lease,session,result;
    static Dictionary<int,Dictionary<string,object>> owned=new Dictionary<int,Dictionary<string,object>>();
    static Dictionary<string,object> sourceBefore;
    static bool inspectFinal;
    delegate bool WindowCallback(IntPtr window,IntPtr parameter);
    [DllImport("user32.dll")] static extern bool EnumWindows(WindowCallback callback,IntPtr parameter);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr window,out uint pid);
    [DllImport("user32.dll")] static extern bool IsWindow(IntPtr window);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32.dll")] static extern short GetAsyncKeyState(int key);
    [DllImport("user32.dll",SetLastError=true)] static extern uint SendInput(uint count,INPUT[] inputs,int size);
    [DllImport("kernel32.dll",SetLastError=true)] static extern IntPtr CreateToolhelp32Snapshot(uint flags,uint pid);
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)] static extern bool Process32FirstW(IntPtr snapshot,ref PROCESSENTRY32 entry);
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)] static extern bool Process32NextW(IntPtr snapshot,ref PROCESSENTRY32 entry);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
    [StructLayout(LayoutKind.Sequential,CharSet=CharSet.Unicode)] struct PROCESSENTRY32 {
        public uint size,usage,pid;public UIntPtr heap;public uint module,threads,parentPid;public int priority;public uint flags;
        [MarshalAs(UnmanagedType.ByValTStr,SizeConst=260)] public string filename;
    }
    [StructLayout(LayoutKind.Sequential)] struct KEYBDINPUT {public ushort key,scan;public uint flags,time;public UIntPtr extra;}
    [StructLayout(LayoutKind.Explicit,Size=24)] struct INPUTUNION {[FieldOffset(0)]public KEYBDINPUT keyboard;}
    [StructLayout(LayoutKind.Sequential)] struct INPUT {public uint type;public INPUTUNION data;}
    // 下列COM前缀、GUID及10018来自Microsoft Windows SDK 10.0.26100.0的
    // um/UIAutomationClient.idl；不是CAESAR私有接口，也不依赖猜测的vtable位置。
    [StructLayout(LayoutKind.Sequential)] struct UIAPOINT {public int x,y;}
    [ComImport,Guid("352ffba8-0973-437c-a61f-f64cafd81df9"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface NativeCondition {}
    [ComImport,Guid("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface NativeAutomation {
        [return:MarshalAs(UnmanagedType.Bool)] bool CompareElements(NativeElement first,NativeElement second);
        [return:MarshalAs(UnmanagedType.Bool)] bool CompareRuntimeIds([MarshalAs(UnmanagedType.SafeArray,SafeArraySubType=VarEnum.VT_I4)]int[] first,[MarshalAs(UnmanagedType.SafeArray,SafeArraySubType=VarEnum.VT_I4)]int[] second);
        NativeElement GetRootElement();NativeElement ElementFromHandle(IntPtr handle);NativeElement ElementFromPoint(UIAPOINT point);NativeElement GetFocusedElement();
        NativeElement GetRootElementBuildCache(IntPtr cache);NativeElement ElementFromHandleBuildCache(IntPtr handle,IntPtr cache);NativeElement ElementFromPointBuildCache(UIAPOINT point,IntPtr cache);NativeElement GetFocusedElementBuildCache(IntPtr cache);
        [return:MarshalAs(UnmanagedType.IUnknown)] object CreateTreeWalker(NativeCondition condition);
        [return:MarshalAs(UnmanagedType.IUnknown)] object GetControlViewWalker();
        [return:MarshalAs(UnmanagedType.IUnknown)] object GetContentViewWalker();
        [return:MarshalAs(UnmanagedType.IUnknown)] object GetRawViewWalker();
        NativeCondition GetRawViewCondition();NativeCondition GetControlViewCondition();NativeCondition GetContentViewCondition();
        [return:MarshalAs(UnmanagedType.IUnknown)] object CreateCacheRequest();
        NativeCondition CreateTrueCondition();
    }
    [ComImport,Guid("d22108aa-8ac5-49a5-837b-37bbb3d7591e"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface NativeElement {
        void SetFocus();[return:MarshalAs(UnmanagedType.SafeArray,SafeArraySubType=VarEnum.VT_I4)]int[] GetRuntimeId();
        NativeElement FindFirst(int scope,NativeCondition condition);NativeElements FindAll(int scope,NativeCondition condition);
        NativeElement FindFirstBuildCache(int scope,NativeCondition condition,IntPtr cache);NativeElements FindAllBuildCache(int scope,NativeCondition condition,IntPtr cache);NativeElement BuildUpdatedCache(IntPtr cache);
        [return:MarshalAs(UnmanagedType.Struct)]object GetCurrentPropertyValue(int property);
        [return:MarshalAs(UnmanagedType.Struct)]object GetCurrentPropertyValueEx(int property,[MarshalAs(UnmanagedType.Bool)]bool ignoreDefault);
        [return:MarshalAs(UnmanagedType.Struct)]object GetCachedPropertyValue(int property);
        [return:MarshalAs(UnmanagedType.Struct)]object GetCachedPropertyValueEx(int property,[MarshalAs(UnmanagedType.Bool)]bool ignoreDefault);
        [return:MarshalAs(UnmanagedType.IUnknown)]object GetCurrentPatternAs(int pattern,ref Guid iid);
        [return:MarshalAs(UnmanagedType.IUnknown)]object GetCachedPatternAs(int pattern,ref Guid iid);
        [return:MarshalAs(UnmanagedType.IUnknown)]object GetCurrentPattern(int pattern);
    }
    [ComImport,Guid("14314595-b4bc-4055-95f2-58f2e42c9855"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface NativeElements {int GetLength();NativeElement GetElement(int index);}
    [ComImport,Guid("828055ad-355b-4435-86d5-3b51c14a9b1b"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface NativeLegacy {
        void Select(int flags);void DoDefaultAction();void SetValue([MarshalAs(UnmanagedType.LPWStr)]string value);int GetCurrentChildId();
        [return:MarshalAs(UnmanagedType.BStr)]string GetCurrentName();[return:MarshalAs(UnmanagedType.BStr)]string GetCurrentValue();[return:MarshalAs(UnmanagedType.BStr)]string GetCurrentDescription();
        uint GetCurrentRole();uint GetCurrentState();[return:MarshalAs(UnmanagedType.BStr)]string GetCurrentHelp();[return:MarshalAs(UnmanagedType.BStr)]string GetCurrentKeyboardShortcut();
        NativeElements GetCurrentSelection();[return:MarshalAs(UnmanagedType.BStr)]string GetCurrentDefaultAction();
    }

    static void Need(bool condition,string message){if(!condition)throw new InvalidOperationException(message);}
    static string Text(Dictionary<string,object> value,string key){object item;Need(value.TryGetValue(key,out item)&&item is string,"Missing string field: "+key);return (string)item;}
    static Dictionary<string,object> Object(Dictionary<string,object> value,string key){object item;Need(value.TryGetValue(key,out item)&&item is Dictionary<string,object>,"Missing object field: "+key);return (Dictionary<string,object>)item;}
    static bool Bool(Dictionary<string,object> value,string key,bool fallback){object item;if(!value.TryGetValue(key,out item))return fallback;Need(item is bool,"Expected boolean: "+key);return (bool)item;}
    static int Integer(object value,int low,int high){Need(value is int||value is long,"A JSON integer is required.");long number=Convert.ToInt64(value);Need(number>=low&&number<=high,"Integer outside the validated bound.");return (int)number;}
    static int Number(Dictionary<string,object> value,string key,int low,int high){object item;Need(value.TryGetValue(key,out item),"Missing integer: "+key);return Integer(item,low,high);}
    static string Full(string path){Need(!String.IsNullOrWhiteSpace(path)&&Path.IsPathRooted(path)&&Path.GetPathRoot(path).Length>=3,"An absolute path is required.");foreach(string part in path.Replace('/','\\').Split('\\'))Need(part!="."&&part!="..","Path traversal is not allowed.");string full=Path.GetFullPath(path);return full.Length>Path.GetPathRoot(full).Length?full.TrimEnd('\\'):full;}
    static bool Same(string a,string b){return a.Equals(b,StringComparison.OrdinalIgnoreCase);}
    static bool Within(string path,string directory){return Same(path,directory)||path.StartsWith(directory.TrimEnd('\\')+"\\",StringComparison.OrdinalIgnoreCase);}
    static void Real(string path,bool directory){Need(directory?Directory.Exists(path):File.Exists(path),"Required real path does not exist: "+path);for(string item=path;!String.IsNullOrEmpty(item);item=Path.GetDirectoryName(item))Need((File.GetAttributes(item)&FileAttributes.ReparsePoint)==0,"Links and junctions are not allowed: "+item);}
    static string Hash(string path){using(var file=File.OpenRead(path))using(var sha=SHA256.Create())return BitConverter.ToString(sha.ComputeHash(file)).Replace("-","").ToLowerInvariant();}
    static Dictionary<string,object> ReadJson(string path,int bound){Real(path,false);Need(new FileInfo(path).Length<=bound,"JSON exceeds validated size.");var value=Json.Deserialize<Dictionary<string,object>>(File.ReadAllText(path,Encoding.UTF8));Need(value!=null,"JSON object required.");return value;}
    static Dictionary<string,object> Fingerprint(string path){if(!File.Exists(path))return new Dictionary<string,object>{{"exists",false}};Real(path,false);var info=new FileInfo(path);return new Dictionary<string,object>{{"exists",true},{"source",Full(path)},{"bytes",info.Length},{"mtime_utc",info.LastWriteTimeUtc.ToString("o")},{"sha256",Hash(path)}};}
    static string Digest(Dictionary<string,object> value){object hash;return value.TryGetValue("sha256",out hash)?(string)hash:null;}
    static DateTime Utc(string value){DateTime parsed;Need(DateTime.TryParse(value,CultureInfo.InvariantCulture,DateTimeStyles.RoundtripKind,out parsed)&&parsed.Kind!=DateTimeKind.Unspecified,"An explicit UTC/offset timestamp is required.");return parsed.ToUniversalTime();}
    static void CheckLease(){
        Need(lease!=null,"Complete native_operations lease is required.");foreach(string field in LeaseFields)Need(!String.IsNullOrWhiteSpace(Text(lease,field)),"Incomplete lease.");
        string leaseJob=Full(Text(lease,"job"));Real(leaseJob,true);Need(Within(job,leaseJob),"Worker job must be within lease.job.");
        string rootLock=Full(Text(lease,"root_lock")),jobLock=Full(Text(lease,"job_lock"));
        Need(Same(rootLock,Path.Combine(parentRoot,"native-operation.lock")),"Software lock must match parent_root.");
        Need(Same(jobLock,Path.Combine(leaseJob,"native-operation.lock"))&&!Same(rootLock,jobLock),"Job lock path is invalid.");
        foreach(string path in new[]{rootLock,jobLock}){var actual=ReadJson(path,16384);foreach(string field in LeaseFields)Need(Text(actual,field)==Text(lease,field),"Native lock ownership changed: "+field);}
    }
    static void CheckContext(){
        CheckLease();Real(sessionPath,false);Need(Hash(sessionPath)==sessionHash,"GUI session manifest changed during operation.");
        foreach(string path in Directory.EnumerateFileSystemEntries(job)){string name=Path.GetFileName(path);if(name.StartsWith("MODEL.",StringComparison.OrdinalIgnoreCase)||Same(name,"CONTROLU")||Same(name,"C2CHAIN"))Need((File.GetAttributes(path)&FileAttributes.ReparsePoint)==0,"Native job entries cannot be links.");}
        using(var hive=RegistryKey.OpenBaseKey(RegistryHive.CurrentUser,RegistryView.Registry32))using(var settings=hive.OpenSubKey(@"Software\Intergraph CAS\CAESAR II\11.00\Settings",false)){
            Need(settings!=null,"Native application settings unavailable.");string data=settings.GetValue("Default Data Path") as string,name=settings.GetValue("JobName") as string;
            Need(data!=null&&data.EndsWith("\\",StringComparison.Ordinal)&&Same(Full(data),job)&&name!=null&&Same(name,"MODEL"),"Registry job context does not match the new copy.");
        }
        string control=Path.Combine(job,"CONTROLU");Real(control,false);Need(new FileInfo(control).Length<=1024*1024,"CONTROLU is outside its validated bound.");string prefix=Encoding.Unicode.GetString(File.ReadAllBytes(control)).Split('\0')[0].TrimEnd(' ');Need(Same(prefix,modelBase),"CONTROLU does not point to the new copy.");
        Need(Hash(Path.Combine(sourceJob,"MODEL._A"))==Text(session,"source_model_a_sha256"),"Source _A changed; GUI action refused.");
    }
    static void LoadSession(){
        sessionPath=Full(Text(request,"session_file"));Need(Within(sessionPath,job),"GUI session manifest must be within the copy job.");
        sessionHash=Text(request,"session_sha256");Real(sessionPath,false);Need(Hash(sessionPath)==sessionHash,"GUI session manifest SHA mismatch.");session=ReadJson(sessionPath,65536);
        Need(Text(session,"schema")=="caesar-native-gui-session/1","Unsupported GUI session schema.");
        Need(Text(session,"lease_token")==Text(lease,"token")&&Same(Full(Text(session,"job_directory")),job)&&Same(Full(Text(session,"source_job_directory")),sourceJob),"GUI session is not bound to this lease and copy.");
        Need(Bool(session,"created_as_new_copy",false),"Only a newly created copy is allowed.");
        string mode=Text(session,"root_mode"),phase=Text(session,"phase");Need(mode=="new_process"||mode=="parent_attested_existing_c2","Unsupported GUI root ownership mode.");Need(phase=="before_open"||phase=="job_open","Unsupported GUI session phase.");
        DateTime created=Utc(Text(session,"created_at_utc")),leased=Utc(Text(lease,"created_at"));Need(created>=leased.AddSeconds(-2)&&created<=DateTime.UtcNow.AddSeconds(5),"GUI session creation time is outside this lease.");
        Need(Text(session,"source_model_a_sha256")==Text(session,"initial_model_a_sha256"),"Initial copy must preserve source _A.");
        object rows;Need(session.TryGetValue("processes",out rows)&&rows is IList&&((IList)rows).Count>0&&((IList)rows).Count<=32,"GUI session requires 1..32 owned process records.");
        int rootPid=Number(session,"root_pid",1,Int32.MaxValue);
        foreach(object item in (IList)rows){var row=item as Dictionary<string,object>;Need(row!=null,"Invalid session process record.");int pid=Number(row,"pid",1,Int32.MaxValue);string name=Text(row,"executable_name");Need(Pins.ContainsKey(name),"GUI process role is not allowlisted.");DateTime started=Utc(Text(row,"started_at_utc"));Need((mode=="parent_attested_existing_c2"&&pid==rootPid||started>=leased.AddSeconds(-2))&&started<=DateTime.UtcNow.AddSeconds(5),"GUI process predates this lease.");Need(!owned.ContainsKey(pid),"Duplicate session PID.");owned.Add(pid,row);}
        Need(owned.ContainsKey(rootPid)&&Same(Text(owned[rootPid],"executable_name"),"c2.exe"),"The GUI session root must be the explicitly owned c2.exe.");
        if(phase=="job_open"){Number(session,"root_window_handle",1,Int32.MaxValue);Need(Text(session,"root_full_window_title").IndexOf(modelBase,StringComparison.OrdinalIgnoreCase)>=0,"Root title evidence must contain the full copy MODEL path.");}
        if(Text(request,"operation")!="inspect"&&Text(request,"operation")!="open_job"&&Text(request,"operation")!="close_session")Need(phase=="job_open","Before opening the copy only inspect/open_job are allowed.");
        if(request.ContainsKey("target")){int targetPid=Number(Object(request,"target"),"pid",1,Int32.MaxValue);Need(owned.ContainsKey(targetPid),"Target PID is not owned by the GUI session.");if(Text(request,"operation")=="send_shortcut")Need(Same(Text(owned[targetPid],"executable_name"),"prepip.exe"),"Ctrl+R/Ctrl+E are allowed only in Classic Piping Input.");}
    }
    static Dictionary<int,int> Parents(){
        var rows=new Dictionary<int,int>();IntPtr snapshot=CreateToolhelp32Snapshot(2,0);Need(snapshot!=new IntPtr(-1),"Cannot read process ancestry.");
        try{var entry=new PROCESSENTRY32();entry.size=(uint)Marshal.SizeOf(entry);if(Process32FirstW(snapshot,ref entry))do{if(entry.pid<=Int32.MaxValue&&entry.parentPid<=Int32.MaxValue)rows[(int)entry.pid]=(int)entry.parentPid;}while(Process32NextW(snapshot,ref entry));}finally{CloseHandle(snapshot);}return rows;
    }
    static Process VerifyProcess(int pid,bool allowExited){
        Need(owned.ContainsKey(pid),"PID is not owned by this GUI session.");var record=owned[pid];Process process;
        try{process=Process.GetProcessById(pid);if(process.HasExited){process.Dispose();if(allowExited)return null;throw new InvalidOperationException("Owned process has exited.");}}catch(ArgumentException){if(allowExited)return null;throw;}
        try{
            DateTime actual=process.StartTime.ToUniversalTime(),expected=Utc(Text(record,"started_at_utc"));Need(Math.Abs((actual-expected).Ticks)<=TimeSpan.TicksPerMillisecond,"PID start time changed; possible PID reuse.");
            string executable=Full(process.MainModule.FileName),name=Text(record,"executable_name");Need(Same(executable,Path.Combine(install,name))&&Hash(executable)==Pins[name],"GUI process is not the pinned install executable.");
            int root=Number(session,"root_pid",1,Int32.MaxValue);
            if(pid!=root){var parents=Parents();var seen=new HashSet<int>();int current=pid;while(current!=root){Need(seen.Add(current)&&parents.ContainsKey(current),"GUI process ancestry cannot be verified.");current=parents[current];Need(current>0,"GUI process is outside the owned c2 session.");}}
            return process;
        }catch{process.Dispose();throw;}
    }
    static List<Dictionary<string,object>> ProcessEvidence(){var rows=new List<Dictionary<string,object>>();foreach(var pair in owned){using(Process process=VerifyProcess(pair.Key,true)){rows.Add(new Dictionary<string,object>{{"pid",pair.Key},{"executable_name",Text(pair.Value,"executable_name")},{"started_at_utc",Text(pair.Value,"started_at_utc")},{"alive",process!=null}});}}return rows;}
    static List<IntPtr> Windows(int pid){var windows=new List<IntPtr>();EnumWindows((window,unused)=>{uint actual;GetWindowThreadProcessId(window,out actual);if(actual==(uint)pid&&IsWindowVisible(window))windows.Add(window);return true;},IntPtr.Zero);return windows;}
    static Dictionary<string,object> Info(AutomationElement element,bool values){
        var current=element.Current;var row=new Dictionary<string,object>{{"name",current.Name},{"automation_id",current.AutomationId},{"class_name",current.ClassName},{"control_type",current.ControlType.ProgrammaticName},{"framework_id",current.FrameworkId},{"process_id",current.ProcessId},{"enabled",current.IsEnabled},{"offscreen",current.IsOffscreen},{"password",current.IsPassword},{"window_handle",current.NativeWindowHandle},{"runtime_id",element.GetRuntimeId()}};
        row["supported_patterns"]=element.GetSupportedPatterns().Select(supported=>supported.ProgrammaticName).ToArray();
        object pattern;if(element.TryGetCurrentPattern(SelectionItemPattern.Pattern,out pattern))row["selected"]=((SelectionItemPattern)pattern).Current.IsSelected;
        if(element.TryGetCurrentPattern(SelectionPattern.Pattern,out pattern))row["can_select_multiple"]=((SelectionPattern)pattern).Current.CanSelectMultiple;
        if(element.TryGetCurrentPattern(ExpandCollapsePattern.Pattern,out pattern))row["expand_collapse_state"]=((ExpandCollapsePattern)pattern).Current.ExpandCollapseState.ToString();
        if(element.TryGetCurrentPattern(TogglePattern.Pattern,out pattern))row["toggle_state"]=((TogglePattern)pattern).Current.ToggleState.ToString();
        if(values&&!current.IsPassword&&element.TryGetCurrentPattern(ValuePattern.Pattern,out pattern))row["value"]=((ValuePattern)pattern).Current.Value;
        return row;
    }
    static readonly HashSet<string> SelectorKeys=new HashSet<string>{"name","automation_id","class_name","control_type","framework_id","scope"};
    static void ValidateSelector(Dictionary<string,object> selector){Need(selector.Count>0,"A non-empty semantic selector is required.");foreach(var pair in selector)Need(SelectorKeys.Contains(pair.Key)&&pair.Value is string&&!String.IsNullOrEmpty((string)pair.Value)&&((string)pair.Value).Length<=1024,"Unsupported selector key or value: "+pair.Key);Need(!selector.ContainsKey("scope")||Text(selector,"scope")=="children"||Text(selector,"scope")=="descendants","Unsupported selector scope.");Need(selector.ContainsKey("automation_id")||(selector.ContainsKey("name")&&selector.ContainsKey("control_type"))||(selector.ContainsKey("class_name")&&selector.ContainsKey("control_type")),"Selector needs automation_id, or name/class_name plus control_type.");}
    static bool Matches(AutomationElement element,Dictionary<string,object> selector){var current=element.Current;foreach(var pair in selector){if(pair.Key=="scope")continue;string actual=pair.Key=="name"?current.Name:pair.Key=="automation_id"?current.AutomationId:pair.Key=="class_name"?current.ClassName:pair.Key=="framework_id"?current.FrameworkId:current.ControlType.ProgrammaticName;if(actual!=(string)pair.Value)return false;}return true;}
    static void ValidatePath(object value){Need(value is IList&&((IList)value).Count>0&&((IList)value).Count<=12,"selector_path must contain 1..12 direct-child semantic selectors.");foreach(object item in (IList)value){Need(item is Dictionary<string,object>,"Invalid selector path item.");ValidateSelector((Dictionary<string,object>)item);}}
    static AutomationElement FindControl(AutomationElement root,object path){
        ValidatePath(path);AutomationElement current=root;
        foreach(object item in (IList)path){var selector=(Dictionary<string,object>)item;TreeScope scope=selector.ContainsKey("scope")&&Text(selector,"scope")=="descendants"?TreeScope.Descendants:TreeScope.Children;var children=current.FindAll(scope,Condition.TrueCondition);var matches=new List<AutomationElement>();foreach(AutomationElement child in children)if(child.Current.ProcessId==root.Current.ProcessId&&Matches(child,selector))matches.Add(child);Need(matches.Count==1,"Semantic selector must match exactly one scoped control; count="+matches.Count);current=matches[0];}
        Need(current.Current.ProcessId==root.Current.ProcessId,"Control crossed the verified process boundary.");return current;
    }
    static AutomationElement TargetWindow(Dictionary<string,object> target,bool optional){
        int pid=Number(target,"pid",1,Int32.MaxValue);using(Process process=VerifyProcess(pid,false)){}
        object selectorValue;Dictionary<string,object> selector=null;if(target.TryGetValue("window_selector",out selectorValue)){selector=selectorValue as Dictionary<string,object>;Need(selector!=null,"Invalid window selector.");ValidateSelector(selector);}
        object handle;List<IntPtr> handles;
        if(target.TryGetValue("window_handle",out handle)){int number=Integer(handle,1,Int32.MaxValue);IntPtr window=new IntPtr(number);uint actual;Need(IsWindow(window)&&GetWindowThreadProcessId(window,out actual)!=0&&actual==(uint)pid,"Window handle is stale or belongs to another process.");handles=new List<IntPtr>{window};}else handles=Windows(pid);
        var matches=new List<AutomationElement>();foreach(IntPtr window in handles){AutomationElement element=AutomationElement.FromHandle(window);if(element.Current.ProcessId==pid&&(selector==null||Matches(element,selector)))matches.Add(element);}
        if(optional&&matches.Count==0)return null;Need(matches.Count==1,"Target window must be unique; count="+matches.Count);return matches[0];
    }
    static void BindWindow(AutomationElement window,bool requireModelTitle){
        int pid=window.Current.ProcessId;using(Process process=VerifyProcess(pid,false)){}
        Need(window.Current.IsEnabled&&!window.Current.IsPassword,"Target window is disabled or unsuitable.");
        CheckContext();
        if(Text(session,"phase")=="job_open"){
            IntPtr rootHandle=new IntPtr(Number(session,"root_window_handle",1,Int32.MaxValue));uint rootPid;Need(IsWindow(rootHandle)&&GetWindowThreadProcessId(rootHandle,out rootPid)!=0&&rootPid==(uint)Number(session,"root_pid",1,Int32.MaxValue),"Bound root window changed.");
            var root=AutomationElement.FromHandle(rootHandle);Need(root.Current.Name==Text(session,"root_full_window_title")&&root.Current.Name.IndexOf(modelBase,StringComparison.OrdinalIgnoreCase)>=0,"Root full-path title binding changed.");
        }else Need(!requireModelTitle,"The copy has not been opened and bound.");
        if(Same(Text(owned[pid],"executable_name"),"prepip.exe")){
            string expected=Text(owned[pid],"window_title");Need(window.Current.Name==expected&&expected.TrimEnd().EndsWith("\\MODEL]",StringComparison.OrdinalIgnoreCase)&&expected.IndexOf(Path.GetPathRoot(job),StringComparison.OrdinalIgnoreCase)>=0,"Piping title differs from the observed copy title (including truncation).");
        }else if(requireModelTitle&&pid!=Number(session,"root_pid",1,Int32.MaxValue))Need(window.Current.Name.IndexOf(modelBase,StringComparison.OrdinalIgnoreCase)>=0,"Child window title does not contain the copy MODEL path.");
    }
    static List<Dictionary<string,object>> Tree(AutomationElement root,int depth,int maximum,bool values){
        var rows=new List<Dictionary<string,object>>();var pending=new Queue<Tuple<AutomationElement,int,int>>();pending.Enqueue(Tuple.Create(root,0,-1));
        while(pending.Count>0&&rows.Count<maximum){var pair=pending.Dequeue();if(pair.Item1.Current.ProcessId!=root.Current.ProcessId)continue;int index=rows.Count;var info=Info(pair.Item1,values);info["depth"]=pair.Item2;info["index"]=index;info["parent_index"]=pair.Item3;rows.Add(info);if(pair.Item2<depth){var children=pair.Item1.FindAll(TreeScope.Children,Condition.TrueCondition);foreach(AutomationElement child in children)pending.Enqueue(Tuple.Create(child,pair.Item2+1,index));}}
        result["inspection_truncated"]=pending.Count>0;return rows;
    }
    static void ReleaseCom(object value){if(value!=null&&Marshal.IsComObject(value))Marshal.ReleaseComObject(value);}
    static void LegacyDefault(AutomationElement element,AutomationElement window){
        Need(Bool(request,"allow_legacy_default_action",false),"Control has no InvokePattern; explicit legacy default-action fallback is required.");
        int[] runtime=element.GetRuntimeId();Need(runtime!=null&&runtime.Length>0,"Control has no stable runtime identity for the MSAA bridge.");
        object automationObject=null,patternObject=null;NativeElement nativeRoot=null,matched=null;NativeElements children=null;NativeCondition condition=null;
        try{
            automationObject=Activator.CreateInstance(Type.GetTypeFromCLSID(new Guid("ff48dba4-60ef-4201-aa87-54103eef594e"),true));var automation=(NativeAutomation)automationObject;
            nativeRoot=automation.ElementFromHandle(new IntPtr(window.Current.NativeWindowHandle));Need(Convert.ToInt32(nativeRoot.GetCurrentPropertyValue(30002))==window.Current.ProcessId,"MSAA bridge root belongs to another process.");
            condition=automation.CreateTrueCondition();children=nativeRoot.FindAll((int)TreeScope.Subtree,condition);int count=children.GetLength();Need(count<=5000,"MSAA bridge subtree exceeds its validated bound.");
            int matches=0;for(int index=0;index<count;index++){NativeElement candidate=children.GetElement(index);if(candidate.GetRuntimeId().SequenceEqual(runtime)){matches++;if(matched==null)matched=candidate;else ReleaseCom(candidate);}else ReleaseCom(candidate);}
            Need(matches==1&&matched!=null,"UIA/MSAA bridge must resolve the same unique runtime identity.");
            Need(Convert.ToInt32(matched.GetCurrentPropertyValue(30002))==element.Current.ProcessId&&Convert.ToString(matched.GetCurrentPropertyValue(30005),CultureInfo.InvariantCulture)==element.Current.Name,"MSAA bridge identity changed.");
            Need(Convert.ToBoolean(matched.GetCurrentPropertyValue(30010))&&!Convert.ToBoolean(matched.GetCurrentPropertyValue(30019)),"MSAA bridge target is disabled or protected.");
            patternObject=matched.GetCurrentPattern(10018);var legacy=patternObject as NativeLegacy;Need(legacy!=null,"Control does not expose LegacyIAccessiblePattern.");
            string action=legacy.GetCurrentDefaultAction();Need(!String.IsNullOrWhiteSpace(action),"Control has no MSAA default action.");object expected;if(request.TryGetValue("legacy_default_action_name",out expected))Need(expected is string&&action==(string)expected,"MSAA default action changed.");
            BindWindow(window,false);using(Process process=VerifyProcess(element.Current.ProcessId,false)){}Need(element.Current.IsEnabled&&!element.Current.IsPassword&&element.GetRuntimeId().SequenceEqual(runtime),"Control changed before MSAA action.");
            result["action_backend"]="LegacyIAccessible.DoDefaultAction";result["legacy_default_action"]=action;result["gui_action_invoked"]=true;legacy.DoDefaultAction();
        }finally{ReleaseCom(patternObject);ReleaseCom(matched);ReleaseCom(children);ReleaseCom(condition);ReleaseCom(nativeRoot);ReleaseCom(automationObject);}
    }
    static void Invoke(AutomationElement element,string action,AutomationElement window){
        Need(element.Current.IsEnabled&&!element.Current.IsPassword,"Control is disabled or protected.");object pattern;
        if(action=="invoke"){if(element.TryGetCurrentPattern(InvokePattern.Pattern,out pattern)){result["action_backend"]="UIA.Invoke";result["gui_action_invoked"]=true;((InvokePattern)pattern).Invoke();}else LegacyDefault(element,window);}
        else if(action=="select"||action=="add_to_selection"){Need(element.TryGetCurrentPattern(SelectionItemPattern.Pattern,out pattern),"Control has no SelectionItemPattern.");var selection=(SelectionItemPattern)pattern;result["selection_before"]=selection.Current.IsSelected;result["action_backend"]=action=="select"?"UIA.SelectionItem.Select":"UIA.SelectionItem.AddToSelection";result["gui_action_invoked"]=true;if(action=="select")selection.Select();else selection.AddToSelection();result["selection_after"]=selection.Current.IsSelected;Need(selection.Current.IsSelected,"UIA selection was not preserved.");}
        else if(action=="expand"||action=="collapse"){Need(element.TryGetCurrentPattern(ExpandCollapsePattern.Pattern,out pattern),"Control has no ExpandCollapsePattern.");result["gui_action_invoked"]=true;if(action=="expand")((ExpandCollapsePattern)pattern).Expand();else((ExpandCollapsePattern)pattern).Collapse();}
        else if(action=="set_value"){Need(element.TryGetCurrentPattern(ValuePattern.Pattern,out pattern)&&!((ValuePattern)pattern).Current.IsReadOnly,"Control has no writable ValuePattern.");string value=Text(request,"value");Need(value.Length<=4096,"Value exceeds bound.");object expected;if(request.TryGetValue("expected_value",out expected))Need(expected is string&&((ValuePattern)pattern).Current.Value==(string)expected,"Control value changed before action.");result["gui_action_invoked"]=true;((ValuePattern)pattern).SetValue(value);Need(((ValuePattern)pattern).Current.Value==value,"UIA value did not preserve requested text.");}
        else throw new InvalidOperationException("Unsupported UIA action.");
    }
    static INPUT Key(ushort key,bool up){return new INPUT{type=1,data=new INPUTUNION{keyboard=new KEYBDINPUT{key=key,flags=up?2u:0u}}};}
    static ushort ShortcutKey(string shortcut){Need(shortcut=="Ctrl+R"||shortcut=="Ctrl+E","Only Ctrl+R/Ctrl+E are enabled.");return shortcut=="Ctrl+R"?(ushort)0x52:(ushort)0x45;}
    static void Shortcut(AutomationElement window){
        string shortcut=Text(request,"shortcut");ushort actionKey=ShortcutKey(shortcut);int pid=window.Current.ProcessId;Need(Same(Text(owned[pid],"executable_name"),"prepip.exe"),"Ctrl+R/Ctrl+E are allowed only in Classic Piping Input.");BindWindow(window,true);
        IntPtr handle=new IntPtr(window.Current.NativeWindowHandle);Need(handle!=IntPtr.Zero&&!window.Current.IsOffscreen,"Piping window is not visible.");
        foreach(int key in new[]{0x10,0x11,0x12,0x5B,0x5C,(int)actionKey})Need((GetAsyncKeyState(key)&0x8000)==0,"A shortcut or modifier key is already held; action refused.");
        if(GetForegroundWindow()!=handle)Need(SetForegroundWindow(handle),"Cannot acquire foreground; shortcut was not sent.");
        Need(GetForegroundWindow()==handle,"Foreground changed; shortcut was not sent.");BindWindow(window,true);Need(GetForegroundWindow()==handle,"Foreground changed during validation; shortcut was not sent.");
        result["foreground_before"]=handle.ToInt64();result["gui_action_invoked"]=true;
        uint sent=SendInput(4,new[]{Key(0x11,false),Key(actionKey,false),Key(actionKey,true),Key(0x11,true)},Marshal.SizeOf(typeof(INPUT)));result["send_input_count"]=sent;
        if(sent!=4){result["key_release_count"]=SendInput(2,new[]{Key(actionKey,true),Key(0x11,true)},Marshal.SizeOf(typeof(INPUT)));throw new InvalidOperationException("SendInput was incomplete; shortcut is not retried.");}
        result["foreground_after"]=GetForegroundWindow().ToInt64();result["analysis_action_requested"]=shortcut=="Ctrl+R";result["error_check_action_requested"]=shortcut=="Ctrl+E";
    }
    static void Close(AutomationElement window){BindWindow(window,false);object pattern;Need(window.TryGetCurrentPattern(WindowPattern.Pattern,out pattern),"Window has no WindowPattern.Close.");result["gui_action_invoked"]=true;((WindowPattern)pattern).Close();}
    static int CloseRank(string name){return Same(name,"outp02.exe")?0:Same(name,"slceditor.exe")?1:Same(name,"prepip.exe")?2:3;}
    static void ValidateOperation(string operation){
        Need(new[]{"inspect","wait_main","invoke_control","open_job","send_shortcut","close_window","close_session"}.Contains(operation),"Unsupported GUI operation.");
        if(operation!="close_session"){var target=Object(request,"target");Number(target,"pid",1,Int32.MaxValue);object selector;if(target.TryGetValue("window_selector",out selector)){Need(selector is Dictionary<string,object>,"Invalid window selector.");ValidateSelector((Dictionary<string,object>)selector);}}
        object path;if(operation=="invoke_control"){Need(request.TryGetValue("selector_path",out path),"Missing selector_path.");ValidatePath(path);Need(new[]{"invoke","select","add_to_selection","expand","collapse","set_value"}.Contains(Text(request,"action")),"Unsupported UIA action.");if(Text(request,"action")=="set_value")Text(request,"value");}
        if(operation=="open_job"){Need(request.TryGetValue("path_selector",out path),"Missing path_selector.");ValidatePath(path);Need(request.TryGetValue("open_selector",out path),"Missing open_selector.");ValidatePath(path);string file=Full(Text(request,"model_file"));Need(Same(Path.GetDirectoryName(file),job)&&new[]{"MODEL.C2","MODEL._A"}.Contains(Path.GetFileName(file).ToUpperInvariant()),"Open target must be the bound MODEL.C2 or MODEL._A copy.");Real(file,false);}
        if(operation=="send_shortcut")ShortcutKey(Text(request,"shortcut"));
        if(operation=="open_job"&&request.TryGetValue("open_dialog_selector",out path))ValidatePath(path);
        object number;if(request.TryGetValue("timeout_ms",out number))Integer(number,0,30000);if(request.TryGetValue("max_depth",out number))Integer(number,0,8);if(request.TryGetValue("max_nodes",out number))Integer(number,1,500);Bool(request,"include_values",false);Bool(request,"close_attached_root",false);Bool(request,"allow_legacy_default_action",false);if(request.ContainsKey("legacy_default_action_name"))Text(request,"legacy_default_action_name");
    }
    static void Run(string operation){
        result["ui_queried"]=true;
        if(operation=="inspect"){
            var target=Object(request,"target");if(!target.ContainsKey("window_handle")&&!target.ContainsKey("window_selector")){
                int pid=Number(target,"pid",1,Int32.MaxValue);using(Process process=VerifyProcess(pid,false)){}CheckContext();
                int depth=request.ContainsKey("max_depth")?Number(request,"max_depth",0,8):4,maximum=request.ContainsKey("max_nodes")?Number(request,"max_nodes",1,500):200;
                int remaining=maximum;bool truncated=false;var windows=new List<Dictionary<string,object>>();foreach(IntPtr handle in Windows(pid)){Need(windows.Count<16,"Too many owned top-level windows; specify a window selector.");AutomationElement window=AutomationElement.FromHandle(handle);var info=Info(window,false);if(remaining>0){var controls=Tree(window,depth,remaining,Bool(request,"include_values",false));info["controls"]=controls;remaining-=controls.Count;truncated=truncated||(bool)result["inspection_truncated"];}else{info["controls"]=new object[0];truncated=true;}windows.Add(info);}result["inspection_truncated"]=truncated;
                result["windows"]=windows;result["status"]="native_gui_inspected";CheckContext();result["action_completed"]=true;return;
            }
        }
        if(operation=="close_session"){
            var closed=new List<Dictionary<string,object>>();foreach(var pair in owned.OrderBy(p=>CloseRank(Text(p.Value,"executable_name")))){
                if(pair.Key==Number(session,"root_pid",1,Int32.MaxValue)&&Text(session,"root_mode")=="parent_attested_existing_c2"&&!Bool(request,"close_attached_root",false))continue;
                using(Process process=VerifyProcess(pair.Key,true)){if(process==null)continue;}
                foreach(IntPtr handle in Windows(pair.Key)){var window=AutomationElement.FromHandle(handle);var info=Info(window,false);Close(window);closed.Add(info);}
            }result["close_requests"]=closed;result["status"]="native_gui_session_close_requested";
        }else{
            var target=Object(request,"target");AutomationElement window;
            if(operation=="wait_main"){
                int timeout=request.ContainsKey("timeout_ms")?Number(request,"timeout_ms",0,30000):10000;var timer=Stopwatch.StartNew();
                do{CheckContext();window=TargetWindow(target,true);if(window!=null)break;if(timer.ElapsedMilliseconds>=timeout)throw new TimeoutException("Owned main window did not appear within timeout.");System.Threading.Thread.Sleep(100);}while(true);
            }else window=TargetWindow(target,false);
            result["target_window"]=Info(window,false);
            if(operation=="inspect"){
                CheckContext();int depth=request.ContainsKey("max_depth")?Number(request,"max_depth",0,8):4,maximum=request.ContainsKey("max_nodes")?Number(request,"max_nodes",1,500):200;
                result["controls"]=Tree(window,depth,maximum,Bool(request,"include_values",false));result["status"]="native_gui_inspected";
            }else if(operation=="wait_main"){BindWindow(window,false);result["status"]="native_gui_window_found";}
            else if(operation=="invoke_control"){BindWindow(window,true);AutomationElement element=FindControl(window,request["selector_path"]);result["control_before"]=Info(element,false);CheckContext();Invoke(element,Text(request,"action"),window);result["status"]="native_gui_control_invoked";}
            else if(operation=="open_job"){
                Need(window.Current.ProcessId==Number(session,"root_pid",1,Int32.MaxValue),"Open dialog must belong to the owned c2 root.");BindWindow(window,false);
                if(request.ContainsKey("open_dialog_selector")){
                    Invoke(FindControl(window,request["open_dialog_selector"]),"invoke",window);var timer=Stopwatch.StartNew();AutomationElement dialog=null;
                    do{CheckContext();var candidates=new List<AutomationElement>();foreach(IntPtr handle in Windows(window.Current.ProcessId)){var item=AutomationElement.FromHandle(handle);if(item.Current.ClassName=="#32770")candidates.Add(item);}Need(candidates.Count<=1,"Multiple root dialogs; cannot choose an open dialog.");if(candidates.Count==1){dialog=candidates[0];break;}Need(timer.ElapsedMilliseconds<(request.ContainsKey("timeout_ms")?Number(request,"timeout_ms",0,30000):10000),"Open dialog did not appear.");System.Threading.Thread.Sleep(100);}while(true);window=dialog;
                }
                Need(window.Current.ClassName=="#32770","Job open input must be an owned common file dialog.");AutomationElement input=FindControl(window,request["path_selector"]);object value;Need(input.TryGetCurrentPattern(ValuePattern.Pattern,out value)&&!((ValuePattern)value).Current.IsReadOnly,"Job path control is not writable.");string file=Full(Text(request,"model_file"));result["gui_action_invoked"]=true;((ValuePattern)value).SetValue(file);Need(Same(((ValuePattern)value).Current.Value,file),"Open dialog did not preserve the bound copy path.");AutomationElement button=FindControl(window,request["open_selector"]);CheckContext();Invoke(button,"invoke",window);result["status"]="native_gui_job_open_requested";
            }else if(operation=="send_shortcut"){Shortcut(window);result["status"]="native_gui_shortcut_sent";}
            else {Close(window);result["status"]="native_gui_window_close_requested";}
        }
        CheckContext();result["action_completed"]=true;
    }
    [STAThread] public static int Main(string[] args){
        result=new Dictionary<string,object>{{"schema","caesar-native-gui-worker/1"},{"status","not_started"},{"bitness",IntPtr.Size*8},{"ui_queried",false},{"gui_action_invoked",false},{"action_completed",false},{"analysis_action_requested",false},{"error_check_action_requested",false},{"solver_completion_verified",false},{"native_output_ready",false},{"stress_analysis_verified",false}};int exit=1;
        try{
            Need(args.Length==2,"Expected request JSON and new result JSON paths.");string input=Full(args[0]);request=ReadJson(input,4*1024*1024);Need(Text(request,"schema")=="caesar-native-gui-request/1","Unsupported GUI request schema.");
            job=Full(Text(request,"job_directory"));parentRoot=Full(Text(request,"parent_root"));sourceJob=Full(Text(request,"source_job_directory"));Real(job,true);Real(parentRoot,true);Real(sourceJob,true);Need(!Same(job,sourceJob),"GUI job must be a newly created copy, not the source job.");Need(Within(input,job),"Request must be within the copy job.");
            string output=Full(args[1]);Need(Within(output,job)&&!Same(input,output)&&Same(Path.GetExtension(output),".json"),"Result must be a separate JSON within the copy job.");Real(Path.GetDirectoryName(output),true);Need(!File.Exists(output)&&!Directory.Exists(output),"Result must be new; existing files cannot be overwritten.");resultPath=output;
            result["job_directory"]=job;result["parent_root"]=parentRoot;result["source_job_directory"]=sourceJob;
            lease=Object(request,"lease");CheckLease();result["lease_token"]=Text(lease,"token");Need(IntPtr.Size==4,"GUI bridge requires an x86 .NET Framework host.");
            string operation=Text(request,"operation");result["operation"]=operation;ValidateOperation(operation);modelBase=Path.Combine(job,"MODEL");Real(modelBase+"._A",false);Need(Hash(modelBase+"._A")==Text(request,"model_a_sha256"),"Copy _A fingerprint mismatch.");result["model_a_before"]=Fingerprint(modelBase+"._A");
            LoadSession();sourceBefore=Fingerprint(Path.Combine(sourceJob,"MODEL._A"));Need(Digest(sourceBefore)==Text(session,"source_model_a_sha256"),"Source _A fingerprint mismatch.");result["source_model_a_before"]=sourceBefore;
            install=Full(Text(request,"install_directory"));Real(install,true);var profile=new List<Dictionary<string,object>>();foreach(var pin in Pins){string file=Path.Combine(install,pin.Key);Real(file,false);Need(Hash(file)==pin.Value,"Unvalidated GUI executable build: "+pin.Key);profile.Add(new Dictionary<string,object>{{"name",pin.Key},{"sha256",pin.Value}});}result["profile"]=profile;
            CheckContext();result["processes_before"]=ProcessEvidence();inspectFinal=true;Run(operation);exit=0;
        }catch(Exception error){result["error"]=error.ToString();result["status"]="native_gui_worker_failed";}
        finally{
            if(inspectFinal){try{CheckLease();var after=Fingerprint(Path.Combine(sourceJob,"MODEL._A"));result["source_model_a_after"]=after;result["model_a_after"]=Fingerprint(modelBase+"._A");Need(Digest(after)==Digest(sourceBefore),"Source _A changed during GUI operation.");var evidence=ProcessEvidence();result["processes_after"]=evidence;result["registered_processes_still_alive"]=evidence.Any(row=>(bool)row["alive"]);result["all_session_processes_exited_verified"]=false;result["requires_parent_session_tracking"]=true;}catch(Exception error){result["final_guard_error"]=error.ToString();exit=1;}}
            if(exit!=0){result["status"]="native_gui_worker_failed";result["action_completed"]=false;}
            string output=Json.Serialize(result);if(resultPath!=null){try{using(var file=new FileStream(resultPath,FileMode.CreateNew,FileAccess.Write,FileShare.Read))using(var writer=new StreamWriter(file,new UTF8Encoding(false)))writer.Write(output);}catch(Exception error){result["result_write_error"]=error.ToString();result["status"]="native_gui_worker_failed";result["action_completed"]=false;exit=1;output=Json.Serialize(result);}}Console.WriteLine(output);
        }return exit;
    }
}
