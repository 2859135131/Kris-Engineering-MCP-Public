// 32位厂商原生工况与分析准备桥；父进程管理双锁、作业定位、版本配置和超时。
// 只调用已核实的公共方法，不创建Window、不运行求解程序、不修改注册表或释放锁。
using System;
using System.IO;
using System.Text;
using System.Reflection;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Security.Cryptography;
using System.Web.Script.Serialization;
using System.Text.RegularExpressions;
using Microsoft.Win32;

internal static class SlceWorker {
    static string sandbox, parentRoot, resultPath, stagePath, install, modelBase;
    static Dictionary<string,object> lease;
    static readonly string[] LeaseFields={"token","job","operation","root_lock","job_lock","created_at"};
    static Type handler;
    static System.Windows.Application application;
    static bool initialized;
    static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 16 * 1024 * 1024, RecursionLimit = 48 };
    static readonly Dictionary<string,string> Pins = new Dictionary<string,string> {
        {"SLCEData.dll","06fa74d61a2c0297eb02d1426fdecd5e8a9b19690567b8891095fde26d3972ec"},
        {"SLCEDataHandler.dll","3f6ee02a87b351f68d8a1fc041e045786e01b07a5412cade65ae554815cb5f68"},
        {"SLCEditor.exe","f6a26df3985bbd2f1de721f4566d6939c578cc050eb014f82e53baf0b1ba674d"}
    };
    static readonly string[,] Fields = {
        {"Number","number"},{"BypassLoadCase","exclude"},{"Name","name"},{"Definition","definition"},
        {"StressType","stress_type"},{"AltSustained","alternate_sus_occ"},{"Cycles","load_cycles"},
        {"OutputStatus","output_status"},{"OutputType","output_type"},{"CombinationMethod","combination_method"},
        {"Snubbers","snubbers_active"},{"HangerStiffness","hanger_stiffness"},{"ElasticModulus","elastic_modulus"},
        {"ElbowStiffeningPressure","elbow_stiffening_pressure"},{"ElbowStiffeningElasticModulus","elbow_stiffening_elastic_modulus"},
        {"SusOccCaseSh","sus_occ_case_sh"},{"FrictionMultiplier","friction_multiplier"},{"OccLoadFactor","occ_load_factor"},
        {"FlangeAnalysisTemperature","flange_analysis_temperature"},{"LimitStateLoadType","limit_state_load_type"}
    };
    static void Require(bool value,string message) { if(!value)throw new InvalidOperationException(message); }
    static string Text(Dictionary<string,object> request,string key) {
        object value;Require(request.TryGetValue(key,out value) && value is string,"Missing string request field: "+key);return (string)value;
    }
    static string Full(string path) {
        Require(!String.IsNullOrWhiteSpace(path)&&Path.IsPathRooted(path)&&Path.GetPathRoot(path).Length>=3&&Path.GetPathRoot(path).Replace('/','\\').EndsWith("\\",StringComparison.Ordinal),"An absolute path is required.");
        foreach(string part in path.Replace('/','\\').Split('\\'))Require(part!=".."&&part!=".","Path traversal is not allowed.");
        string full=Path.GetFullPath(path);return full.Length>Path.GetPathRoot(full).Length?full.TrimEnd('\\'):full;
    }
    static bool Within(string path,string directory) {
        return path.Equals(directory,StringComparison.OrdinalIgnoreCase)||path.StartsWith(directory.TrimEnd('\\')+"\\",StringComparison.OrdinalIgnoreCase);
    }
    static void NoLinks(string path,bool directory) {
        Require(directory?Directory.Exists(path):File.Exists(path),"Required real path does not exist: "+path);
        string current=path;
        while(!String.IsNullOrEmpty(current)) {
            Require((File.GetAttributes(current)&FileAttributes.ReparsePoint)==0,"Links and directory junctions are not allowed: "+current);
            string parent=Path.GetDirectoryName(current);if(parent==current)break;current=parent;
        }
    }
    static Dictionary<string,object> ReadJson(string path,int maxBytes) {
        NoLinks(path,false);Require(new FileInfo(path).Length<=maxBytes,"JSON file exceeds the input bound.");
        var value=Json.Deserialize<Dictionary<string,object>>(File.ReadAllText(path,Encoding.UTF8));
        Require(value!=null,"A JSON object is required.");return value;
    }
    static void CheckLease() {
        Require(lease!=null,"native_operations lease is required.");
        foreach(string field in LeaseFields)Require(!String.IsNullOrEmpty(Text(lease,field)),"Incomplete native_operations lease.");
        string job=Full(Text(lease,"job"));NoLinks(job,true);
        Require(Within(sandbox,job),"Worker job must be contained in lease.job.");
        string rootLock=Full(Text(lease,"root_lock")),jobLock=Full(Text(lease,"job_lock"));
        Require(rootLock.Equals(Path.Combine(parentRoot,"native-operation.lock"),StringComparison.OrdinalIgnoreCase),"Software lock path does not match parent_root.");
        Require(jobLock.Equals(Path.Combine(job,"native-operation.lock"),StringComparison.OrdinalIgnoreCase),"Job lock path does not match lease.job.");
        Require(Path.GetFileName(rootLock)=="native-operation.lock"&&!rootLock.Equals(jobLock,StringComparison.OrdinalIgnoreCase),"Software and job locks must be distinct native-operation.lock files.");
        foreach(string path in new[]{rootLock,jobLock}) {
            var actual=ReadJson(path,16384);
            foreach(string field in LeaseFields)Require(Text(actual,field)==Text(lease,field),"Native lock ownership changed: "+field);
        }
    }
    static void CheckJobFiles() {
        foreach(string path in Directory.EnumerateFileSystemEntries(sandbox)) {
            string name=Path.GetFileName(path);
            if(name.StartsWith("MODEL.",StringComparison.OrdinalIgnoreCase)||name.Equals("CONTROLU",StringComparison.OrdinalIgnoreCase)||name.Equals("C2CHAIN",StringComparison.OrdinalIgnoreCase))
                Require((File.GetAttributes(path)&FileAttributes.ReparsePoint)==0,"Native job entries cannot be links: "+name);
        }
    }
    static string Hash(string path) {
        using(var stream=File.OpenRead(path))using(var sha=SHA256.Create())return BitConverter.ToString(sha.ComputeHash(stream)).Replace("-","").ToLowerInvariant();
    }
    static Dictionary<string,object> Fingerprint(string path) {
        if(!File.Exists(path))return new Dictionary<string,object>{{"exists",false}};
        NoLinks(path,false);var info=new FileInfo(path);
        return new Dictionary<string,object>{{"exists",true},{"source",Full(path)},{"bytes",info.Length},
            {"mtime_utc",info.LastWriteTimeUtc.ToString("o")},{"mtime_utc_ticks",info.LastWriteTimeUtc.Ticks},{"sha256",Hash(path)}};
    }
    static string Digest(Dictionary<string,object> value) { object digest;return value.TryGetValue("sha256",out digest)?(string)digest:null; }
    static bool HasJ(Dictionary<string,object> value) {return Digest(value)!=null&&(long)value["bytes"]>0;}
    static void CheckJHeader(string path) {
        // 已实证2019经典_J的显式VER/11文件头；不是完整二进制解析，内容仍交给厂商loader核验。
        byte[] head=new byte[7];using(var stream=File.OpenRead(path))Require(stream.Read(head,0,head.Length)==head.Length,"Native _J header is truncated.");
        Require(head[0]==(byte)'V'&&head[1]==(byte)'E'&&head[2]==(byte)'R'&&BitConverter.ToSingle(head,3)==11.0f,"Unsupported native _J version/header.");
    }
    static void Stage(string value) { if(stagePath!=null)File.AppendAllText(stagePath,DateTime.UtcNow.ToString("o")+" "+value+Environment.NewLine); }
    static object Scalar(object value) {
        if(value==null)return null;
        Type type=value.GetType();
        if(type.IsEnum)return new Dictionary<string,object>{{"name",value.ToString()},{"code",Convert.ToInt64(value,CultureInfo.InvariantCulture)}};
        if(value is double || value is float) {
            double number=Convert.ToDouble(value,CultureInfo.InvariantCulture);
            Require(!Double.IsNaN(number)&&!Double.IsInfinity(number),"Non-finite native DTO value.");
        }
        Require(type.IsPrimitive || value is decimal || value is string,"Unsupported native DTO value: "+type.FullName);return value;
    }
    static List<Dictionary<string,object>> ReadCases(object collection) {
        var rows=new List<Dictionary<string,object>>();
        foreach(object item in (IEnumerable)collection) {
            var row=new Dictionary<string,object>();
            for(int i=0;i<Fields.GetLength(0);i++) {
                PropertyInfo property=item.GetType().GetProperty(Fields[i,0],BindingFlags.Public|BindingFlags.Instance);
                Require(property!=null&&property.CanRead&&property.GetIndexParameters().Length==0,"Native DTO property unavailable: "+Fields[i,0]);
                row[Fields[i,1]]=Scalar(property.GetValue(item,null));
            }
            rows.Add(row);Require(rows.Count<=999,"Native load case count exceeds validated bound.");
        }
        return rows;
    }
    static object Typed(object value,Type type) {
        Type nullable=Nullable.GetUnderlyingType(type);
        if(value==null) {Require(nullable!=null||type==typeof(string),"Null is not valid for "+type.Name);return null;}
        if(nullable!=null)return Typed(value,nullable);
        if(type.IsEnum) {
            object parsed;
            var pair=value as Dictionary<string,object>;
            if(pair!=null) {
                Require(pair.ContainsKey("name")&&pair["name"] is string,"Enum object requires an exact native name.");
                Require(Enum.IsDefined(type,(string)pair["name"]),"Unknown native enum member for "+type.Name);
                parsed=Enum.Parse(type,(string)pair["name"],false);
                if(pair.ContainsKey("code")) {
                    Require(IsNumber(pair["code"]),"Enum code must be a JSON integer.");
                    double code=Convert.ToDouble(pair["code"],CultureInfo.InvariantCulture);
                    Require(!Double.IsNaN(code)&&!Double.IsInfinity(code)&&Math.Truncate(code)==code&&code==Convert.ToInt64(parsed),"Enum name/code conflict.");
                }
            } else {Require(value is string,"Enum request must use a native name or name/code pair.");Require(Enum.IsDefined(type,(string)value),"Unknown native enum member for "+type.Name);parsed=Enum.Parse(type,(string)value,false);}
            Require(Enum.IsDefined(type,parsed),"Unknown native enum member for "+type.Name);return parsed;
        }
        if(type==typeof(string)){Require(value is string,"String field has wrong JSON type.");return value;}
        if(type==typeof(bool)){Require(value is bool,"Boolean field has wrong JSON type.");return value;}
        Require(IsNumber(value),"Numeric field must be a JSON number.");double number=Convert.ToDouble(value,CultureInfo.InvariantCulture);
        Require(!Double.IsNaN(number)&&!Double.IsInfinity(number),"Numeric field must be finite.");
        if(type==typeof(int))Require(Math.Truncate(number)==number&&number>=Int32.MinValue&&number<=Int32.MaxValue,"Integer field is not an integer.");
        return Convert.ChangeType(value,type,CultureInfo.InvariantCulture);
    }
    static bool IsNumber(object value) {
        return value is byte||value is sbyte||value is short||value is ushort||value is int||value is uint||value is long||value is ulong||value is float||value is double||value is decimal;
    }
    static void SetCase(object item,string property,object value,bool direct) {
        PropertyInfo target=item.GetType().GetProperty(property,BindingFlags.Public|BindingFlags.Instance);
        Require(target!=null&&target.CanWrite,"Native DTO setter unavailable: "+property);
        object typed=Typed(value,target.PropertyType);
        if(direct) {
            MethodInfo setter=item.GetType().GetMethod("Set"+property,new Type[]{target.PropertyType});
            Require(setter!=null,"Public import-style native setter unavailable: "+property);setter.Invoke(item,new object[]{typed});
        } else target.SetValue(item,typed,null);
    }
    static void CheckDefinition(object item,int number) {
        string definition=(string)item.GetType().GetProperty("Definition").GetValue(item,null);
        var tokens=Regex.Matches(definition,@"([+-]?)(\d+(?:\.\d*)?|\.\d+)?([A-Z]+\d*)");
        Require(tokens.Count>0,"Native definition has no supported load terms.");
        int consumed=0,index=0;
        var expected=new List<KeyValuePair<string,double>>();
        foreach(Match token in tokens) {
            Require(token.Index==consumed&&(index==0||token.Groups[1].Value!=""),"Unsupported native load definition syntax.");
            consumed+=token.Length;index++;
            string load=token.Groups[3].Value;
            double factor=token.Groups[2].Success?Double.Parse(token.Groups[2].Value,CultureInfo.InvariantCulture):1.0;
            if(token.Groups[1].Value=="-")factor=-factor;
            if(Regex.IsMatch(load,@"^L\d+$"))Require(Int32.Parse(load.Substring(1))<number&&Int32.Parse(load.Substring(1))>0,"Combination reference must target a previous load case.");
            expected.Add(new KeyValuePair<string,double>(load,factor));
        }
        Require(consumed==definition.Length,"Unsupported characters in native definition.");
        int count=0;
        foreach(object component in (IEnumerable)item.GetType().GetProperty("Components").GetValue(item,null)) {
            Require(count<expected.Count,"Native definition parser returned extra terms.");
            string load=(string)component.GetType().GetField("load").GetValue(component);
            double factor=(double)component.GetType().GetField("factor").GetValue(component);
            Require(load==expected[count].Key&&Math.Abs(factor-expected[count].Value)<=1e-12,"Native definition parser did not preserve the requested load terms.");count++;
        }
        Require(count==expected.Count,"Native definition parser omitted load terms.");
    }
    static List<Dictionary<string,object>> ApplyCases(Assembly data,object collection,object requested,bool persistedInput) {
        var old=new Dictionary<int,Dictionary<string,object>>();
        foreach(var row in ReadCases(collection))old.Add(Convert.ToInt32(row["number"]),row);
        var incoming=new List<Dictionary<string,object>>();
        Require(requested is IEnumerable&&!(requested is string),"cases must be a JSON array.");
        foreach(object value in (IEnumerable)requested) {
            var row=value as Dictionary<string,object>;Require(row!=null,"Each requested load case must be a JSON object.");incoming.Add(row);
        }
        Require(incoming.Count>0&&incoming.Count<=999,"Requested load case count must be 1..999.");
        var known=new HashSet<string>();for(int i=0;i<Fields.GetLength(0);i++)known.Add(Fields[i,1]);
        Type caseType=data.GetType("SLCEData.LoadCase.StaticLoadCase",true);
        MethodInfo clear=collection.GetType().GetMethod("Clear",Type.EmptyTypes);
        MethodInfo add=collection.GetType().GetMethod("Add",new Type[]{caseType});
        Require(clear!=null&&add!=null,"Native load case collection mutation contract unavailable.");
        clear.Invoke(collection,new object[0]);
        Type library=data.GetType("SLCEData.DataLibrary",true);
        object recommended=library.GetProperty("Recommended",BindingFlags.Public|BindingFlags.Static).GetValue(null,null);
        recommended.GetType().GetMethod("Clear",Type.EmptyTypes).Invoke(recommended,new object[0]);
        var provenance=new List<Dictionary<string,object>>();
        for(int n=0;n<incoming.Count;n++) {
            var supplied=incoming[n];foreach(string key in supplied.Keys)Require(known.Contains(key),"Unknown requested case field: "+key);
            Require(supplied.ContainsKey("number")&&supplied.ContainsKey("definition")&&supplied.ContainsKey("stress_type"),"Each case requires number, definition and stress_type.");
            int number=(int)Typed(supplied["number"],typeof(int));Require(number==n+1,"Native load case numbers must be consecutive from one.");
            object item=Activator.CreateInstance(caseType);
            var baseline=new Dictionary<string,object>();
            for(int f=0;f<Fields.GetLength(0);f++)baseline[Fields[f,1]]=Scalar(caseType.GetProperty(Fields[f,0]).GetValue(item,null));
            if(old.ContainsKey(number))baseline=old[number];
            var origins=new Dictionary<string,object>();
            // 全部20项均有厂商公共Set方法；使用数据传输层的直接赋值路径，
            // 避免UI属性setter因当前控件禁用而覆盖已读回的native_current字段。
            for(int f=0;f<Fields.GetLength(0);f++) {
                string property=Fields[f,0],field=Fields[f,1];bool explicitValue=supplied.ContainsKey(field);
                object value=explicitValue?supplied[field]:baseline[field];
                if(field=="definition") {
                    Require(value is string,"definition must be a string.");string definition=((string)value).Replace(" ","").ToUpperInvariant();
                    string prefix="L"+number.ToString(CultureInfo.InvariantCulture)+"=";
                    if(definition.StartsWith(prefix,StringComparison.Ordinal))definition=definition.Substring(prefix.Length);
                    value=definition;
                }
                SetCase(item,property,value,true);
                origins[field]=explicitValue?"request_explicit":old.ContainsKey(number)?(persistedInput?"native_current":"native_recommendation_unpersisted"):"native_constructor_default";
            }
            CheckDefinition(item,number);add.Invoke(collection,new object[]{item});
            provenance.Add(new Dictionary<string,object>{{"number",number},{"fields",origins}});
        }
        string previousStress=null;
        foreach(object item in (IEnumerable)collection) {
            string stress=item.GetType().GetProperty("StressType").GetValue(item,null).ToString();
            Require(stress!="UNDEFINED","A physical load case requires a defined stress type.");
            bool alternate=(bool)item.GetType().GetProperty("AltSustained").GetValue(item,null);
            if(alternate)Require((stress=="SUS"||stress=="OCC")&&previousStress=="OPE","Alternate SUS/OCC must immediately follow its operating case.");
            previousStress=stress;
        }
        return provenance;
    }
    static void Native(string name) {
        CheckLease();CheckJobFiles();CheckJobLocation();Stage("before-"+name);MethodInfo method=handler.GetMethod(name,BindingFlags.Public|BindingFlags.Static);
        Require(method!=null,"Public native method unavailable: "+name);method.Invoke(null,new object[0]);Stage("after-"+name);
    }
    static object Function(Type functions,string name) {
        CheckLease();CheckJobFiles();CheckJobLocation();Stage("before-DataFunctions-"+name);
        MethodInfo method=functions.GetMethod(name,BindingFlags.Public|BindingFlags.Static);
        Require(method!=null,"Public SLCEditor wrapper unavailable: "+name);
        object value=method.Invoke(null,new object[0]);Stage("after-DataFunctions-"+name+"-"+value);return value;
    }
    static void PrepareAnalysis(Dictionary<string,object> result,object collection) {
        CheckLease();CheckJobFiles();CheckJobLocation();
        string chainPath=Path.Combine(sandbox,"C2CHAIN");var before=Fingerprint(chainPath);
        result["chain_before"]=before;result["prepare_started_at_utc"]=DateTime.UtcNow.ToString("o");
        Assembly editor=Assembly.LoadFrom(Path.Combine(install,"SLCEditor.exe"));
        Require(editor.GetName().Version.ToString()=="11.0.0.4800","SLCEditor wrapper version mismatch.");
        Type functions=editor.GetType("SLCEData.DataFunctions",true);
        object check=Function(functions,"ErrorCheck");result["error_check_enum"]=Scalar(check);
        Require(check!=null&&check.GetType().IsEnum&&check.ToString()=="NoErrors"&&Convert.ToInt32(check)==0,"Native load-case checking must return NoErrors (0).");
        result["error_check_result"]=check.ToString();result["error_check_numeric"]=Convert.ToInt32(check);
        result["save_invoked"]=true;object saved=Function(functions,"Save");result["save_return"]=saved;
        Require(saved is bool&&(bool)saved,"Native public Save wrapper did not return true.");
        result["cases_after_save"]=ReadCases(collection);
        result["analyze_invoked"]=true;object analyzed=Function(functions,"Analyze");result["analyze_return"]=analyzed;
        Require(analyzed is bool&&(bool)analyzed,"Native public Analyze preparation wrapper did not return true.");
        var after=Fingerprint(chainPath);result["chain"]=after;
        Require(Digest(after)!=null&&(long)after["bytes"]>0&&(long)after["bytes"]<=2048,"Analysis preparation did not produce a bounded C2CHAIN.");
        bool changed=Digest(before)==null||Digest(before)!=Digest(after)||!before["mtime_utc"].Equals(after["mtime_utc"])||!before["bytes"].Equals(after["bytes"]);
        result["chain_changed_since_prepare"]=changed;Require(changed,"C2CHAIN is unchanged; preparation cannot reuse an old chain.");
        result["chain_text"]=Encoding.Default.GetString(File.ReadAllBytes(chainPath)).Trim();
        result["prepare_completed_at_utc"]=DateTime.UtcNow.ToString("o");result["analysis_prepared"]=true;
    }
    static void CheckJobLocation() {
        // 只读注册表；定位值的设置与CAS还原由外层事务完成。
        using(var hive=RegistryKey.OpenBaseKey(RegistryHive.CurrentUser,RegistryView.Registry32))
        using(var settings=hive.OpenSubKey(@"Software\Intergraph CAS\CAESAR II\11.00\Settings",false)) {
            Require(settings!=null,"Native application settings unavailable.");
            string data=settings.GetValue("Default Data Path") as string;
            string name=settings.GetValue("JobName") as string;
            Require(data!=null&&data.EndsWith("\\",StringComparison.Ordinal)&&Full(data).Equals(sandbox,StringComparison.OrdinalIgnoreCase),"Registry data path is not bound to the worker job with a trailing backslash.");
            Require(name!=null&&name.Equals("MODEL",StringComparison.OrdinalIgnoreCase),"Registry JobName is not MODEL.");
        }
        string control=Path.Combine(sandbox,"CONTROLU");NoLinks(control,false);
        string text=Encoding.Unicode.GetString(File.ReadAllBytes(control));
        string actual=text.Split('\0')[0].TrimEnd(' ');
        Require(actual.Equals(modelBase,StringComparison.OrdinalIgnoreCase),"CONTROLU points outside the worker job.");
    }
    [STAThread]
    public static int Main(string[] args) {
        var result=new Dictionary<string,object>{{"schema","caesar-native-load-cases-worker/1"},{"status","not_started"},
            {"format_verified",false},{"persisted_readback_verified",false},{"analyze_invoked",false},
            {"solver_invoked",false},{"native_output_ready",false},{"stress_analysis_verified",false},
            {"analysis_prepared",false},{"vendor_code_loaded",false},{"vendor_supported_sdk_claim",false},
            {"bitness",IntPtr.Size*8},{"case_count",0},{"cases",new object[0]},{"unknown_fields",new object[0]}};
        Dictionary<string,object> request=null,beforeJ=null;ResolveEventHandler resolver=null;
        bool inspectFinal=false;int exit=1;
        try {
            Require(args.Length==2,"Expected request JSON and result JSON paths.");
            string requestPath=Full(args[0]);request=ReadJson(requestPath,16*1024*1024);
            Require(Text(request,"schema")=="caesar-native-load-cases-request/1","Unknown request schema.");
            string operation=Text(request,"operation");result["operation"]=operation;
            Require(operation=="read"||operation=="save_roundtrip"||operation=="apply_cases"||operation=="prepare_analysis","Unsupported operation.");
            sandbox=Full(Text(request,"job_directory"));NoLinks(sandbox,true);
            parentRoot=Full(Text(request,"parent_root"));NoLinks(parentRoot,true);
            result["job_directory"]=sandbox;result["parent_root"]=parentRoot;
            Require(Within(requestPath,sandbox),"Request JSON must be within the worker job.");
            string outputPath=Full(args[1]);
            Require(Within(outputPath,sandbox)&&!outputPath.Equals(requestPath,StringComparison.OrdinalIgnoreCase)&&Path.GetExtension(outputPath).Equals(".json",StringComparison.OrdinalIgnoreCase),"Result must be a separate JSON within the worker job.");
            NoLinks(Path.GetDirectoryName(outputPath),true);
            Require(!File.Exists(outputPath)&&!Directory.Exists(outputPath),"Result JSON must be new; existing files cannot be overwritten.");
            string log=outputPath+".stages.log";
            Require(!File.Exists(log)&&!Directory.Exists(log),"Stage log must be new.");
            resultPath=outputPath;stagePath=log;
            object rawLease;Require(request.TryGetValue("lease",out rawLease)&&rawLease is Dictionary<string,object>,"Complete native_operations lease is required.");
            lease=(Dictionary<string,object>)rawLease;CheckLease();result["lease_token"]=Text(lease,"token");
            Require(IntPtr.Size==4,"This native profile requires a 32-bit .NET Framework host.");
            modelBase=Path.Combine(sandbox,"MODEL");CheckJobFiles();
            string expectedA=Text(request,"model_a_sha256");Require(Hash(modelBase+"._A")==expectedA,"Native _A fingerprint mismatch.");
            beforeJ=Fingerprint(modelBase+"._J");bool persistedInput=HasJ(beforeJ);
            result["input_j"]=beforeJ;result["input_j_present_nonempty"]=persistedInput;result["model_a_sha256"]=expectedA;
            if(persistedInput)CheckJHeader(modelBase+"._J");
            result["input_j_header_verified"]=persistedInput;
            object expectedJ=null;request.TryGetValue("model_j_sha256",out expectedJ);
            if(persistedInput)Require(expectedJ is string,"A non-empty native _J requires its expected SHA256.");
            if(expectedJ!=null)Require(expectedJ is string&&Digest(beforeJ)==(string)expectedJ,"Native _J fingerprint mismatch.");
            if(operation=="read"||operation=="save_roundtrip")Require(persistedInput,"Read and roundtrip require a non-empty persisted native _J; recommendations are not saved input.");
            object requested=null;bool suppliedCases=request.TryGetValue("cases",out requested);
            if(operation=="apply_cases"||operation=="prepare_analysis"&&!persistedInput)
                Require(suppliedCases&&requested is IList&&((IList)requested).Count>0,"Explicit cases are required when applying or preparing without a persisted _J.");
            if(suppliedCases)Require((operation=="apply_cases"||operation=="prepare_analysis")&&requested is IList&&((IList)requested).Count>0,"cases are accepted only as a non-empty apply/prepare array.");
            install=Full(Text(request,"install_directory"));NoLinks(install,true);
            var assemblies=new List<Dictionary<string,object>>();
            foreach(var pin in Pins) {
                string dll=Path.Combine(install,pin.Key);NoLinks(dll,false);Require(Hash(dll)==pin.Value,"Unvalidated native assembly build: "+pin.Key);
                assemblies.Add(new Dictionary<string,object>{{"name",pin.Key},{"sha256",pin.Value},{"bytes",new FileInfo(dll).Length}});
            }
            result["assemblies"]=assemblies;CheckLease();CheckJobLocation();inspectFinal=true;
            // 预留新日志，不覆盖其他进程或旧运行的文件。
            using(new FileStream(stagePath,FileMode.CreateNew,FileAccess.Write,FileShare.Read)){}
            Directory.SetCurrentDirectory(sandbox);
            System.Threading.Thread.CurrentThread.CurrentCulture=CultureInfo.GetCultureInfo("en-US");
            System.Threading.Thread.CurrentThread.CurrentUICulture=CultureInfo.GetCultureInfo("en-US");
            Environment.SetEnvironmentVariable("PATH",install+";"+Environment.GetEnvironmentVariable("PATH"));
            // 只注册厂商资源字典所需的pack URI；不创建Window、不调用Run。
            Stage("before-WPF-resource-bootstrap");application=new System.Windows.Application();
            application.ShutdownMode=System.Windows.ShutdownMode.OnExplicitShutdown;Stage("after-WPF-resource-bootstrap");
            resolver=(sender,eventArgs)=> {string dll=Path.Combine(install,new AssemblyName(eventArgs.Name).Name+".dll");return File.Exists(dll)?Assembly.LoadFrom(dll):null;};
            AppDomain.CurrentDomain.AssemblyResolve+=resolver;
            CheckLease();CheckJobLocation();Stage("before-native-assembly-load");result["vendor_code_loaded"]=true;
            Assembly data=Assembly.LoadFrom(Path.Combine(install,"SLCEData.dll"));
            Assembly bridge=Assembly.LoadFrom(Path.Combine(install,"SLCEDataHandler.dll"));
            Require(data.GetName().Version.ToString()=="11.0.0.4800"&&bridge.GetName().Version.ToString()=="0.0.0.0","Native DTO/handler assembly version mismatch.");
            handler=bridge.GetType("DataC.DataHandler",true);Native("Init");initialized=true;Native("LoadData");
            Type library=data.GetType("SLCEData.DataLibrary",true);
            Require(!(bool)library.GetProperty("FortranError",BindingFlags.Public|BindingFlags.Static).GetValue(null,null),"Native loader reported FortranError.");
            object collection=library.GetProperty("LoadCases",BindingFlags.Public|BindingFlags.Static).GetValue(null,null);
            result["cases_before"]=ReadCases(collection);
            result["cases_before_source"]=persistedInput?"native_persisted_J":"native_recommendations_unpersisted";
            if(suppliedCases) {
                Stage("before-apply-cases");result["field_provenance"]=ApplyCases(data,collection,requested,persistedInput);Stage("after-apply-cases");
                result["unrequested_fields_are_not_source_evidence"]=true;
            }
            var cases=ReadCases(collection);result["cases_requested_effective"]=cases;result["cases"]=cases;result["case_count"]=cases.Count;Require(cases.Count>0,"Native loader returned no cases.");
            if(operation=="prepare_analysis") {
                PrepareAnalysis(result,collection);
                // 公共wrapper可同步/规范化DTO；准备阶段也返回实际20字段。
                result["cases_after_prepare"]=ReadCases(collection);result["cases"]=result["cases_after_prepare"];
                result["case_count"]=((List<Dictionary<string,object>>)result["cases"]).Count;
            } else if(operation!="read") {
                Native("SaveData");result["cases_after_save"]=ReadCases(collection);result["cases"]=result["cases_after_save"];
            }
            var outputJ=Fingerprint(modelBase+"._J");result["output_j"]=outputJ;Require(HasJ(outputJ),"Native _J missing or empty after operation.");CheckJHeader(modelBase+"._J");
            result["file_sha256"]=Digest(outputJ);result["native_binary_offsets_used"]=false;
            if(operation=="read") {
                Require(Digest(outputJ)==Digest(beforeJ),"Native _J changed during readback.");
                result["format_verified"]=true;result["persisted_readback_verified"]=true;result["status"]="native_load_cases_read";
            } else {
                result["status"]=operation=="prepare_analysis"?"native_analysis_prepared_pending_solver":"native_load_cases_saved_pending_new_process_readback";
                result["requires_new_process_readback"]=true;
            }
            exit=0;
        } catch(Exception error) {
            result["status"]="native_load_cases_worker_failed";result["error"]=error.ToString();
            result["format_verified"]=false;result["persisted_readback_verified"]=false;
        } finally {
            if(initialized&&handler!=null) {
                try{Native("CleanUp");}catch(Exception error){result["cleanup_error"]=error.ToString();exit=1;}
            }
            if(resolver!=null)AppDomain.CurrentDomain.AssemblyResolve-=resolver;
            if(inspectFinal&&request!=null) {
                try {
                    CheckLease();var finalA=Fingerprint(modelBase+"._A");var finalJ=Fingerprint(modelBase+"._J");result["final_model_a"]=finalA;result["final_j"]=finalJ;
                    Require(Digest(finalA)==Text(request,"model_a_sha256"),"Physical input _A changed during case/prepare operation.");
                    if(Text(request,"operation")=="read")Require(Digest(finalJ)==Digest(beforeJ),"Native _J changed during readback cleanup.");
                    object outputJ;if(result.TryGetValue("output_j",out outputJ))Require(Digest(finalJ)==Digest((Dictionary<string,object>)outputJ),"Native _J changed after the operation snapshot.");
                }catch(Exception error){result["final_fingerprint_error"]=error.ToString();exit=1;}
            }
            if(exit!=0){result["format_verified"]=false;result["persisted_readback_verified"]=false;result["analysis_prepared"]=false;result["status"]="native_load_cases_worker_failed";}
            string output=Json.Serialize(result);
            if(resultPath!=null) {
                try {using(var file=new FileStream(resultPath,FileMode.CreateNew,FileAccess.Write,FileShare.Read))using(var writer=new StreamWriter(file,new UTF8Encoding(false)))writer.Write(output);}
                catch(Exception error) {result["result_write_error"]=error.ToString();result["format_verified"]=false;result["persisted_readback_verified"]=false;result["analysis_prepared"]=false;result["status"]="native_load_cases_worker_failed";exit=1;output=Json.Serialize(result);}
            }
            Console.WriteLine(output);
        }
        return exit;
    }
}
