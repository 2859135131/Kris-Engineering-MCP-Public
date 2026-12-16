import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import star.base.neo.*;
import star.base.report.*;
import star.common.*;
import star.flow.MassFlowAverageReport;
import star.flow.MassFlowReport;
import star.meshing.*;
import star.post.*;
import star.vis.*;

/** Fixed typed adapter. Never executes a solver, mesh operation, or user Java. */
public class StarccmMcpMacro extends StarMacro {
    private Simulation sim;
    private Properties request;
    private File output, source;
    private int iteration;
    private long sourceBytes, sourceTime;
    private File historySource;
    private long historyBytes, historyTime;
    private final Map<String,Object> result = new LinkedHashMap<String,Object>();
    private final List<String> artifacts = new ArrayList<String>();
    private LookupTable primaryColors,secondaryColors;
    private UserFieldFunction vectorSeedMargin;

    @Override public void execute() {
        sim = getActiveSimulation();
        try {
            output = new File(requiredEnv("STARCCM_MCP_OUTPUT")).getCanonicalFile();
            source = new File(requiredEnv("STARCCM_MCP_SOURCE")).getCanonicalFile();
            if (!output.isDirectory() || !source.isFile()) throw new IllegalArgumentException("Output directory and source SIM must exist");
            File requestFile = new File(output, "request.properties");
            request = new Properties();
            try (InputStream in = new FileInputStream(requestFile)) { request.load(in); }
            iteration = sim.getSimulationIterator().getCurrentIteration();
            sourceBytes = source.length(); sourceTime = source.lastModified();
            AutoSave autosave = sim.getSimulationIterator().getAutoSave();
            autosave.setEnabled(false); autosave.setAutoSaveBatch(false); autosave.setAutoSaveMesh(false);
            result.put("operation", get("operation"));
            result.put("iteration_before", iteration);
            result.put("source", source.getAbsolutePath());
            result.put("source_bytes_before", sourceBytes);
            sim.println("STARCCM_MCP_BEGIN " + get("operation"));
            switch (get("operation")) {
                case "inspect": inspect(); break;
                case "reports": reports(); break;
                case "repair_bindings": repair(); break;
                case "section_scene": scene(); break;
                case "streamline_scene": streamlineScene(); break;
                case "history_inspect": history(false); break;
                case "history_scene": history(true); break;
                default: throw new IllegalArgumentException("Unsupported fixed operation");
            }
            boolean sameIteration = sim.getSimulationIterator().getCurrentIteration() == iteration;
            boolean sameFile = source.length() == sourceBytes && source.lastModified() == sourceTime;
            if(historySource != null) {
                boolean sameHistory=historySource.length()==historyBytes&&historySource.lastModified()==historyTime;
                result.put("history_file_unchanged",sameHistory);
                if(!sameHistory) throw new IllegalStateException("Source solution history changed");
            }
            if (!sameIteration || !sameFile) throw new IllegalStateException("Source file or solution iteration changed");
            result.put("iteration_unchanged", sameIteration);
            result.put("source_file_unchanged", sameFile);
            result.put("source_bytes_after", source.length());
            result.put("iteration_after", sim.getSimulationIterator().getCurrentIteration());
            result.put("no_solver_run", true); result.put("no_mesh_generation", true);
            result.put("artifacts", artifacts); result.put("complete", true); result.put("ok", true);
            writeJson(new File(output, "result.json"), result);
            sim.println("STARCCM_MCP_COMPLETE " + new File(output, "result.json"));
        } catch (Throwable ex) {
            result.put("ok", false); result.put("complete", false);
            result.put("error", ex.getClass().getName() + ": " + ex.getMessage());
            try { if(output != null) writeJson(new File(output, "result.json"), result); } catch (Exception ignored) { }
            throw new IllegalStateException("STARCCM_MCP failed", ex);
        }
    }

    private void history(boolean export) throws Exception {
        historySource=new File(get("history_path")).getCanonicalFile();
        if(!historySource.isFile()||!historySource.getName().toLowerCase(Locale.ROOT).endsWith(".simh"))
            throw new IllegalArgumentException("An existing explicit SIMH file is required");
        historyBytes=historySource.length();historyTime=historySource.lastModified();
        SolutionHistoryManager manager=sim.get(SolutionHistoryManager.class);
        SolutionHistory selected=null;
        for(SolutionHistory h:manager.getSolutionHistories()) {
            h.setAutoRecord(false);
            File path=h.getPath();
            if(path!=null) {
                if(!path.isAbsolute())path=new File(source.getParentFile(),path.getPath());
                if(path.getCanonicalFile().equals(historySource))selected=h;
            }
        }
        // The second argument is Loading=true. It must never create a history file.
        if(selected==null)selected=manager.createForFile(historySource.getAbsolutePath(),true,false);
        selected.setAutoRecord(false);selected.setAutoRescan(false);selected.rescanFile();
        RecordedSolutionView view=selected.createRecordedSolutionView(false);
        List<String> stateNames=new ArrayList<String>(selected.getStateNames());
        if(stateNames.isEmpty())throw new IllegalArgumentException("The SIMH contains no recorded states");
        if(stateNames.size()>5000)throw new IllegalArgumentException("History inventory is limited to 5000 states per job");
        List<Map<String,Object>> states=new ArrayList<Map<String,Object>>();
        for(String state:stateNames) {
            view.setStateName(state);
            states.add(map("state_name",view.getStateName(),"state_index",view.getStateIndex(),
                "physical_time_s",null));
        }
        List<Object> sceneInfo=new ArrayList<Object>();
        for(Scene scene:sim.getSceneManager().getScenes()) {
            List<Object> displayers=new ArrayList<Object>();
            for(DisplayerBase base:scene.getDisplayerManager().getObjects()) {
                if(!(base instanceof Displayer))continue;Displayer displayer=(Displayer)base;
                Map<String,Object> d=map("name",name(displayer),"class",displayer.getClass().getName(),
                    "input_parts",names(displayer.getInputParts().getObjects()),"representation",name(displayer.getRepresentation()));
                if(displayer instanceof ScalarDisplayer) {
                    ScalarDisplayQuantity q=((ScalarDisplayer)displayer).getScalarDisplayQuantity();
                    FieldFunction f=q.getFieldFunction();Units units=q.getUnits();
                    d.put("field_function",f==null?null:f.getFunctionName());
                    d.put("units",units==null?null:units.getPresentationName());d.put("saved_range",q.getRange());
                }
                displayers.add(d);
            }
            sceneInfo.add(map("name",name(scene),"displayers",displayers));
        }
        Map<String,Object> inventory=map("history_path",historySource.getAbsolutePath(),"states",states,
            "state_count",states.size(),"recorded_functions",names(selected.getFunctions()),
            "recorded_inputs",names(selected.getInputs().getObjects()),"scenes",sceneInfo,
            "time_metadata","Unavailable through state-name selection: native time/iteration selectors are independent; use recorded_sections for saved physical times");
        writeJson(new File(output,"history_inventory.json"),inventory);artifacts.add("history_inventory.json");
        result.put("state_count",states.size());result.put("history_path",historySource.getAbsolutePath());
        if(!export){result.putAll(inventory);return;}
        List<Map<String,Object>> chosen=new ArrayList<Map<String,Object>>();
        for(String wanted:list("state_names")) {
                Map<String,Object> found=null;
                for(Map<String,Object> state:states)if(wanted.equals(state.get("state_name")))found=state;
                if(found==null)throw new IllegalArgumentException("Recorded state missing: "+wanted);
                chosen.add(new LinkedHashMap<String,Object>(found));
        }
        List<Object> images=new ArrayList<Object>();
        for(int i=0;i<integer("scenes.count");i++) {
            String prefix="scenes."+i+".";String sceneName=get(prefix+"name");Scene scene=null;
            for(Scene candidate:sim.getSceneManager().getScenes())if(name(candidate).equals(sceneName))scene=candidate;
            if(scene==null)throw new IllegalArgumentException("Scene missing: "+sceneName);
            List<ScalarDisplayer> scalars=new ArrayList<ScalarDisplayer>();
            for(DisplayerBase d:scene.getDisplayerManager().getObjects())if(d instanceof ScalarDisplayer) {
                if(!request.containsKey(prefix+"scalar_displayer")||name(d).equals(get(prefix+"scalar_displayer")))scalars.add((ScalarDisplayer)d);
            }
            if(scalars.isEmpty())throw new IllegalArgumentException("Selected scene has no matching scalar displayer: "+sceneName);
            if(request.containsKey(prefix+"color_range")&&scalars.size()!=1)
                throw new IllegalArgumentException("color_range requires exactly one selected scalar displayer");
            // A state name changes only the view. Every displayer must use its
            // recorded representation, otherwise a scene can keep showing the live solution.
            for(DisplayerBase base:scene.getDisplayerManager().getObjects())if(base instanceof Displayer){
                Displayer d=(Displayer)base;d.setFrozen(false);d.setRepresentation(view.getRepresentation());}
            if(request.containsKey(prefix+"color_range")) {
                ScalarDisplayQuantity q=scalars.get(0).getScalarDisplayQuantity();
                q.setAutoRange(AutoRangeMode.NONE);q.setRange(vector(prefix+"color_range"));
            }
            scene.initializeAndWait();
            for(int j=0;j<chosen.size();j++) {
                Map<String,Object> frame=chosen.get(j);view.setStateName((String)frame.get("state_name"));
                scene.refreshSceneAndWait();
                for(ScalarDisplayer scalar:scalars)if(!scalar.getScalarDisplayQuantity().getFieldValid())
                    throw new IllegalStateException("Recorded field is unavailable for scalar displayer "+name(scalar)+" at "+view.getStateName());
                String filename=String.format(Locale.ROOT,"history_scene_%02d_state_%03d.png",i,j);
                File png=new File(output,filename);scene.printAndWait(png.getAbsolutePath(),1,integer("width"),integer("height"));
                if(!png.isFile()||png.length()==0)throw new IOException("Native PNG export is missing or empty");
                artifacts.add(filename);List<Object> quantities=new ArrayList<Object>();
                for(ScalarDisplayer scalar:scalars){ScalarDisplayQuantity q=scalar.getScalarDisplayQuantity();
                    quantities.add(map("displayer",name(scalar),"field_function",q.getFieldFunction().getFunctionName(),
                        "units",q.getUnits()==null?null:q.getUnits().getPresentationName(),"color_range",q.getRange()));}
                Map<String,Object> row=new LinkedHashMap<String,Object>(frame);row.put("scene",sceneName);row.put("image",filename);
                row.put("actual_state_name",view.getStateName());row.put("actual_physical_time_s",null);
                row.put("representation",name(view.getRepresentation()));row.put("scalar_quantities",quantities);images.add(row);
            }
        }
        writeJson(new File(output,"history_images.json"),map("images",images,"image_count",images.size(),
            "selection","saved states only; no time interpolation","camera","saved native scene camera"));
        artifacts.add("history_images.json");result.put("images",images);result.put("image_count",images.size());
    }

    private void inspect() throws Exception {
        List<Object> regions = new ArrayList<Object>(), parts = new ArrayList<Object>(), reports = new ArrayList<Object>(), meshes = new ArrayList<Object>(), geometries = new ArrayList<Object>();
        for (Region region : sim.getRegionManager().getObjects()) {
            List<Object> boundaries = new ArrayList<Object>();
            for (Boundary boundary : region.getBoundaryManager().getObjects()) boundaries.add(map("name", name(boundary), "qualified_name", name(region)+"/"+name(boundary), "class", boundary.getClass().getName()));
            regions.add(map("name", name(region), "selector", "region:"+name(region), "boundaries", boundaries));
        }
        for (Part part : sim.getPartManager().getObjects()) {
            Map<String,Object> data = map("name", name(part), "class", part.getClass().getName(), "input_parts", names(part.getInputParts().getObjects()));
            if(part instanceof PlaneSection) { PlaneSection p=(PlaneSection)part; data.put("origin_m", p.getOrigin()); data.put("normal", p.getOrientation()); }
            parts.add(data);
        }
        for (Report report : sim.getReportManager().getObjects()) reports.add(reportInfo(report, false));
        for (GeometryPart part : sim.get(SimulationPartManager.class).getParts()) geometries.add(map("name",name(part),"selector","geometry:"+name(part),"class",part.getClass().getName()));
        for (MeshOperation op : sim.get(MeshOperationManager.class).getObjects()) meshes.add(map("name", name(op), "class", op.getClass().getName(), "input_parts", names(op.getInputGeometryObjects().getObjects())));
        Map<String,Object> data=map("regions",regions,"parts",parts,"geometry_parts",geometries,"reports",reports,"mesh_operations",meshes,"iteration",iteration);
        writeJson(new File(output,"inventory.json"),data); artifacts.add("inventory.json"); result.putAll(data);
    }

    private Map<String,Object> reportInfo(Report report, boolean evaluate) {
        Map<String,Object> data=map("name",name(report),"class",report.getClass().getName());
        if(report instanceof AnalysisReport) data.put("input_parts", names(((AnalysisReport)report).getParts().getObjects()));
        if(report instanceof ScalarReport) {FieldFunction f=((ScalarReport)report).getFieldFunction(); data.put("field_function", f==null?null:f.getFunctionName());}
        Units units=report.getUnits(); data.put("display_units",units==null?null:units.getPresentationName()); data.put("display_unit_suffix",units==null?null:units.getSuffix());
        if(evaluate) {
            try {
                double value=report.monitoredValue();
                String error=report.getMonitoredErrorLog();
                if(!Double.isFinite(value)) throw new IllegalStateException("Non-finite report value");
                if(error!=null&&!error.trim().isEmpty()) throw new IllegalStateException(error);
                data.put("value_SI",value);
                data.put("value_display",units==null?value:(report.getIsDeltaValue()?units.convertDeltaOutput(value):units.convertOutput(value)));
                data.put("error",null);
            } catch (Throwable ex) {data.put("value_SI",null);data.put("value_display",null);data.put("error",ex.toString());}
        }
        return data;
    }

    private void reports() throws Exception {
        List<String> selected=list("names"); List<Object> data=new ArrayList<Object>(); int errors=0;
        Set<String> found=new HashSet<String>();
        try(PrintWriter csv=writer(new File(output,"reports.csv"))) {
            csv.println("name,class,field_function,input_parts,display_units,value_display,value_SI,error");
            for(Report report:sim.getReportManager().getObjects()) {
                if(!selected.isEmpty()&&!selected.contains(name(report)))continue;
                found.add(name(report));Map<String,Object> row=reportInfo(report,true);data.add(row);
                if(row.get("error")!=null)errors++;
                String[] keys={"name","class","field_function","input_parts","display_units","value_display","value_SI","error"};
                for(int i=0;i<keys.length;i++){if(i>0)csv.print(',');csv.print(csv(row.get(keys[i])));}csv.println();
                sim.println("STARCCM_MCP_REPORT " + name(report));
            }
        }
        if(!found.containsAll(selected)) {List<String> missing=new ArrayList<String>(selected);missing.removeAll(found);throw new IllegalArgumentException("Unknown report names: "+missing);}
        writeJson(new File(output,"reports.json"),data);artifacts.add("reports.json");artifacts.add("reports.csv");
        result.put("reports",data);result.put("reports_read",data.size());result.put("report_errors",errors);result.put("no_save",true);
        if(errors>0)throw new IllegalStateException(errors+" report(s) failed; inspect reports.json");
    }

    private void repair() throws Exception {
        int count=integer("bindings.count"); boolean dry=bool("dry_run"), onlyEmpty=bool("only_empty");
        List<Binding> validated=new ArrayList<Binding>();List<Object> changes=new ArrayList<Object>();
        // Validate the entire plan before any changes to loaded objects.
        for(int i=0;i<count;i++) {
            String prefix="bindings."+i,kind=get(prefix+".kind"),target=get(prefix+".target");
            List<NamedObject> resolved=new ArrayList<NamedObject>();
            for(String input:list(prefix+".inputs"))resolved.add(resolve(input));
            Binding b=new Binding();b.kind=kind;b.target=target;b.inputs=resolved;
            if(kind.equals("report")) {
                Report r=exactReport(target);if(!(r instanceof AnalysisReport))throw new IllegalArgumentException("Report is not an AnalysisReport: "+target);
                b.object=r;b.before=new ArrayList<Object>(((AnalysisReport)r).getParts().getObjects());
            } else if(kind.equals("part")) {
                Part p=exactPart(target); b.object=p;b.before=new ArrayList<Object>(p.getInputParts().getObjects());
            } else if(kind.equals("mesh_operation")) {
                MeshOperation m=exactMesh(target);
                for(NamedObject n:resolved)if(!(n instanceof GeometryPart))throw new IllegalArgumentException("Mesh inputs must be geometry parts: "+name(n));
                b.object=m;b.before=new ArrayList<Object>(m.getInputGeometryObjects().getObjects());
            } else throw new IllegalArgumentException("Unknown binding kind");
            b.apply=!onlyEmpty||b.before.isEmpty();validated.add(b);
            changes.add(map("kind",kind,"target",target,"before",names(b.before),"requested",names(resolved),"action",b.apply?(dry?"would_update":"updated"):"preserved_nonempty"));
        }
        if(!dry) {
            for(Binding b:validated)if(b.apply) {
                if(b.object instanceof AnalysisReport)((AnalysisReport)b.object).getParts().setObjects(b.inputs);
                else if(b.object instanceof Part)((Part)b.object).setInputPartsCollection(b.inputs);
                else {List<GeometryObject> geometries=new ArrayList<GeometryObject>();for(NamedObject n:b.inputs)geometries.add((GeometryObject)n);((MeshOperation)b.object).getInputGeometryObjects().setObjects(geometries);}
            }
            File save=new File(output,"repaired.sim").getCanonicalFile();
            if(save.equals(source)||save.exists()||!save.getParentFile().equals(output))throw new IllegalArgumentException("Fresh job-local save required");
            sim.saveState(save.getAbsolutePath());artifacts.add("repaired.sim"); result.put("saved_copy",save.getAbsolutePath());
        }
        result.put("dry_run",dry);result.put("only_empty",onlyEmpty);result.put("changes",changes);result.put("no_save",dry);
        writeJson(new File(output,"bindings.json"),changes);artifacts.add("bindings.json");
    }
    private static class Binding {String kind,target;Object object;List<NamedObject> inputs;List<Object> before;boolean apply;}

    private void scene() throws Exception {
        List<NamedObject> regions=new ArrayList<NamedObject>();
        for(String n:list("regions")){
            String exact=n.startsWith("region:")?n.substring("region:".length()):n;
            Region selected=null;for(Region region:sim.getRegionManager().getObjects())if(name(region).equals(exact)){if(selected!=null)throw new IllegalArgumentException("Ambiguous region: "+exact);selected=region;}
            if(selected==null)throw new IllegalArgumentException("Section input region missing: "+exact);
            regions.add(selected);
        }
        double[] origin=vector("origin_m"),normal=vector("normal"),flow=vector("flow_direction");
        String stamp="MCP_"+UUID.randomUUID().toString().replace("-","").substring(0,10);
        PlaneSection plane=sim.getPartManager().createPlaneSection();plane.setPresentationName(stamp+"_section");
        plane.setOrigin(new DoubleVector(origin));plane.setOrientation(new DoubleVector(normal));plane.setInputPartsCollection(regions);
        plane.getSingleValue().setValue(0.0);
        String primary=dotVelocity(flow);
        String secondary="sqrt(max(0.0, mag($$Velocity)*mag($$Velocity)-("+primary+")*("+primary+")))";
        UserFieldFunction axial=field(stamp+"_primary",primary,false),transverse=field(stamp+"_transverse",secondary,false);
        String vectorDefinition=vectorExpression(flow,normal,get("vector_mode"));
        UserFieldFunction planar=field(stamp+"_vectors",vectorDefinition,true);
        Map<String,Object> statistics=map("primary",range(axial,plane),"transverse",range(transverse,plane));
        UserFieldFunction planarMagnitude=field(stamp+"_vector_magnitude","mag($$"+planar.getFunctionName()+")",false);
        statistics.put("projected_vector_magnitude",range(planarMagnitude,plane));
        result.put("section_statistics",statistics);
        // Fail before rendering, while keeping measured ranges in result.json for diagnostics.
        if(bool("vectors")&&get("vector_density").equals("transverse_speed")) {
            double[] edges=vector("density_edges_m_s");
            double fieldMin=((Number)((Map)statistics.get("transverse")).get("minimum_SI")).doubleValue();
            double fieldMax=((Number)((Map)statistics.get("transverse")).get("maximum_SI")).doubleValue();
            if(fieldMin<edges[0]||fieldMax>edges[edges.length-1])throw new IllegalArgumentException(
                "Density intervals do not cover actual transverse speeds: actual minimum="+fieldMin+
                " m/s, maximum="+fieldMax+" m/s; requested density_edges_m_s="+Arrays.toString(edges));
        }
        Scene scene=createScalarScene(stamp);ScalarDisplayer scalar=null;
        for(DisplayerBase candidate:scene.getDisplayerManager().getObjects())if(candidate instanceof ScalarDisplayer){scalar=(ScalarDisplayer)candidate;break;}
        if(scalar==null)throw new IllegalStateException("Native scalar displayer missing");
        for(DisplayerBase candidate:new ArrayList<DisplayerBase>(scene.getDisplayerManager().getObjects()))if(candidate!=scalar)scene.getDisplayerManager().removeObjects(candidate);
        scalar.setFillMode(ScalarFillMode.NODE_SMOOTH);scalar.getInputParts().setObjects(plane);
        scalar.setDisplayMeshBoolean(false);scalar.setLighting(new DoubleVector(new double[]{1,0,0}));
        scalar.getLegend().setVisible(bool("show_legend"));scalar.getLegend().setFontObject(new java.awt.Font("Times New Roman",java.awt.Font.PLAIN,16));
        scalar.getLegend().setColorOfText(java.awt.Color.BLACK);scalar.getLegend().setShadow(false);scalar.getLegend().setNumberOfLabels(5);
        scene.setBackgroundColorMode(BackgroundColorMode.SOLID);scene.getSolidBackgroundColor().setColor(new DoubleVector(new double[]{1,1,1}));scene.setAxesVisible(false);
        // Hide scene annotations through the native API; do not alter exported pixels.
        for(AnnotationProp annotation:scene.getAnnotationPropManager().getObjects())annotation.setVisible(false);
        setCamera(scene);
        primaryColors=customColors(stamp+"_primary_RGB",new double[]{0,0,0,1, .25,0,1,1, .5,0,1,0, .75,1,1,0, 1,1,0,0});
        secondaryColors=customColors(stamp+"_secondary_RGB",new double[]{0,.15,.30,.85, .5,1,1,1, 1,.85,.1,.1});
        export(scene,scalar,axial,vector("primary_range"),"primary.png");
        export(scene,scalar,transverse,vector("secondary_range"),"transverse.png");
        result.put("export_vector_samples",bool("export_vector_samples"));
        if(bool("export_vector_samples"))exportVectorSamples(regions,stamp);
        if(bool("vectors")) {
            List<Object> densityBins=new ArrayList<Object>();
            if(get("vector_density").equals("transverse_speed")) {
                double[] edges=vector("density_edges_m_s"), grids=vector("density_grids");
                String densityDefinition="("+secondary+")*$$"+planar.getFunctionName()+"/max(mag($$"+planar.getFunctionName()+"),1e-12)";
                densityDefinition=guardedVector(densityDefinition,planar);
                UserFieldFunction densityVector=field(stamp+"_density_vectors",densityDefinition,true);
                result.put("density_display_vector_definition",densityDefinition);
                result.put("density_display_vector_note","Magnitude is transverse speed; direction is in-plane velocity. Constant glyph length, density encodes transverse speed.");
                for(int bin=0;bin<grids.length;bin++) {
                    int grid=(int)grids[bin];
                    addVectors(scene,plane,densityVector,stamp+"_arrows_"+bin,grid,edges[bin],edges[bin+1]);
                    densityBins.add(map("minimum_m_s",edges[bin],"maximum_m_s",edges[bin+1],"grid_columns",grid,"grid_rows",Math.max(2,(int)Math.round(grid*(double)integer("height")/integer("width")))));
                }
            } else {
                boolean guardEnabled=number("vector_wall_clearance_m")>0||number("vector_wall_clearance_factor")>0||number("vector_wall_padding_m")>0;
                if(guardEnabled&&(get("vector_length_mode").equals("magnitude")||number("vector_wall_padding_m")>0)) {
                    vectorSeedMargin=scalarSeedMargin(plane,planar,stamp);
                    result.put("vector_display_definition","$$"+planar.getFunctionName());
                    addVectors(scene,plane,planar,stamp+"_arrows",integer("vector_grid"),Double.NaN,Double.NaN);
                } else {
                    String guarded=guardedVector("$$"+planar.getFunctionName(),planar);
                    FieldFunction displayVector=guardEnabled?field(stamp+"_guarded_vectors",guarded,true):planar;
                    result.put("vector_display_definition",guarded);
                    double maximum=((Number)((Map)statistics.get("projected_vector_magnitude")).get("maximum_SI")).doubleValue();
                    addVectors(scene,plane,displayVector,stamp+"_arrows",integer("vector_grid"),guardEnabled?0:Double.NaN,guardEnabled?Math.max(1e-9,maximum*1.01):Double.NaN);
                }
            }
            result.put("vector_planar_field_function",planar.getFunctionName());
            result.put("vector_density",get("vector_density"));
            result.put("vector_wall_clearance_m",number("vector_wall_clearance_m"));
            result.put("vector_wall_clearance_factor",number("vector_wall_clearance_factor"));
            result.put("vector_wall_padding_m",number("vector_wall_padding_m"));
            result.put("density_field",densityBins.isEmpty()?"uniform seed grid":"transverse velocity magnitude, m/s");result.put("density_bins",densityBins);
            if(get("vector_length_mode").equals("constant")) {
                result.put("vector_length_m",number("camera_width_m")*number("vector_length_fraction"));
                result.put("vector_length_mode","constant direction-only glyphs");
            } else {
                result.put("vector_length_mode","magnitude");
                result.put("vector_length_scale_s",number("vector_length_scale_s"));
                result.put("vector_length_definition","glyph_length_m = projected_speed_m_s * vector_length_scale_s; no per-case normalization");
                double maximum=((Number)((Map)statistics.get("projected_vector_magnitude")).get("maximum_SI")).doubleValue();
                result.put("vector_length_max_m",maximum*number("vector_length_scale_s"));
            }
            export(scene,scalar,transverse,vector("secondary_range"),"vectors.png");
        }
        result.put("no_save",true);result.put("fill_mode",scalar.getFillModeEnum().toString());
        result.put("primary_definition",primary);result.put("transverse_definition",secondary);result.put("vector_definition",vectorDefinition);
        result.put("vector_mode",get("vector_mode"));result.put("field_units","m/s");result.put("origin_m",origin);result.put("normal",normal);result.put("flow_direction",flow);
        result.put("camera_center_m",vector("camera_center_m"));result.put("camera_width_m",number("camera_width_m"));
        result.put("camera_up",vector("camera_up"));result.put("pixel_width",integer("width"));result.put("pixel_height",integer("height"));
        result.put("primary_range",vector("primary_range"));result.put("secondary_range",vector("secondary_range"));
        result.put("primary_lookup_table",primaryColors.getPresentationName());result.put("secondary_lookup_table",secondaryColors.getPresentationName());result.put("legend_visible",bool("show_legend"));
        result.put("primary_color_map",colorMap(primaryColors));
        result.put("secondary_color_map",colorMap(secondaryColors));
        writeJson(new File(output,"scene_metadata.json"),result);artifacts.add("scene_metadata.json");
    }

    private List<NamedObject> streamlineRegions(String key) {
        List<NamedObject> selected=new ArrayList<NamedObject>();
        for(String selector:list(key)) {
            String exact=selector.startsWith("region:")?selector.substring(7):selector;
            Region match=null;
            for(Region region:sim.getRegionManager().getObjects())if(name(region).equals(exact)) {
                if(match!=null)throw new IllegalArgumentException("Ambiguous region: "+selector);match=region;
            }
            if(match==null)throw new IllegalArgumentException("Streamline region missing: "+selector);
            selected.add(match);
        }
        return selected;
    }

    private void streamlineScene() throws Exception {
        List<NamedObject> fluids=streamlineRegions("fluid_regions"),solids=streamlineRegions("solid_regions");
        for(NamedObject r:fluids)if(solids.contains(r))throw new IllegalArgumentException("Fluid and solid regions overlap");
        FieldFunction velocity=sim.getFieldFunctionManager().getFunction("Velocity");
        if(velocity==null)throw new IllegalStateException("Original Velocity field is missing");
        Representation representation=(Representation)sim.getRepresentationManager().getObject("Volume Mesh");
        if(representation==null)throw new IllegalStateException("Volume Mesh representation is required");
        String stamp="MCP_3D_"+UUID.randomUUID().toString().replace("-","").substring(0,10);
        UserFieldFunction speed=field(stamp+"_speed","mag($$Velocity)",false);
        speed.setPresentationName("Velocity magnitude");
        PlaneSection seed=sim.getPartManager().createPlaneSection();seed.setPresentationName(stamp+"_seed_plane");
        seed.setInputPartsCollection(fluids);seed.setOrigin(new DoubleVector(vector("seed_origin_m")));
        seed.setOrientation(new DoubleVector(vector("seed_normal")));seed.getSingleValue().setValue(0);
        double[] bounds=vector("display_bounds_m");
        double[] seedBounds=vector("seed_bounds_m");
        String[] margins=new String[3];double maxHalf=0;
        for(int i=0;i<3;i++) {
            double center=(seedBounds[2*i]+seedBounds[2*i+1])/2,half=(seedBounds[2*i+1]-seedBounds[2*i])/2;
            margins[i]="(abs($$Position["+i+"]-("+center+"))-"+half+")";maxHalf=Math.max(maxHalf,half);
        }
        UserFieldFunction roi=sim.getFieldFunctionManager().createFieldFunction();roi.setFunctionName(stamp+"_seed_box_margin");
        roi.setPresentationName(stamp+"_seed_box_margin");roi.getTypeOption().setSelected(FieldFunctionTypeOption.Type.SCALAR);
        roi.setDimensions(Dimensions.Builder().length(1).build());roi.setDefinition("max(max("+margins[0]+","+margins[1]+"),"+margins[2]+")");
        ThresholdPart localSeeds=sim.getPartManager().createThresholdPart();localSeeds.setPresentationName(stamp+"_bounded_seed_plane");
        localSeeds.setInputPartsCollection(Arrays.<NamedObject>asList(seed));localSeeds.setFieldFunction(roi);
        localSeeds.setRange(new DoubleVector(new double[]{-maxHalf,0}),sim.getUnitsManager().getUnits("m"));localSeeds.setMode(ThresholdMode.BETWEEN_TAG);
        StreamPart stream=sim.getPartManager().createStreamPart();stream.setPresentationName(stamp+"_original_velocity_streamlines");
        sim.println("STARCCM_MCP_STREAM_BEGIN grid="+get("seed_grid"));
        stream.setInputPartsCollection(fluids);stream.setFieldFunction(velocity);stream.setMode(SeedMode.PART);
        boolean explicitSeeds=request.containsKey("seed_points_m.count");
        List<NamedObject> exactSeeds=new ArrayList<NamedObject>();List<Object> seedReadback=new ArrayList<Object>();
        if(explicitSeeds) {
            if(integer("seed_points_m.count")<1||integer("seed_points_m.count")>4096)
                throw new IllegalArgumentException("Explicit seed count must be between 1 and 4096");
            for(int i=0;i<integer("seed_points_m.count");i++) {
                double[] xyz=vector("seed_points_m."+i);
                PointPart point=sim.getPartManager().createPointPart();point.setPresentationName(stamp+"_seed_id_"+i);
                point.setInputPartsCollection(fluids);point.setCoordinateSystem(sim.getCoordinateSystemManager().getLabCoordinateSystem());
                point.setFollowMotion(false);point.setPoint(new DoubleVector(xyz));exactSeeds.add(point);
                seedReadback.add(map("id",i,"name",name(point),"requested_xyz_m",xyz,"actual_xyz_m",point.getPoint()));
            }
            validateExplicitSeeds(exactSeeds,speed,representation,stamp);
            stream.getSourceSeed().setSeedSources(exactSeeds);
        } else stream.getSourceSeed().setSeedSources(Arrays.<NamedObject>asList(localSeeds));
        double[] grid=explicitSeeds?new double[]{80,80}:vector("seed_grid");
        stream.getSourceSeed().setNGridPoints(new IntVector(new int[]{(int)grid[0],(int)grid[1]}));
        stream.getSourceSeed().setRandom(false);stream.setSolver(StreamPartSolver.SRK_ADAPTIVE);
        IntegrationSolver integrator=stream.getIntegrator();
        integrator.setDirection(get("direction").equals("both")?IntegrationDirection.BOTH:
            get("direction").equals("forward")?IntegrationDirection.FORWARD:IntegrationDirection.BACKWARD);
        integrator.setInitialIntegrationStep(.2);integrator.setMaxPropagation(number("max_propagation_m"));integrator.setMaximumNumberOfSteps(4000);
        stream.getAdaptiveIntegrator().setMinStep(.01);stream.getAdaptiveIntegrator().setMaxStep(.5);stream.getAdaptiveIntegrator().setMaxError(1e-6);
        Scene scene=createScalarScene(stamp);
        for(DisplayerBase d:new ArrayList<DisplayerBase>(scene.getDisplayerManager().getObjects()))scene.getDisplayerManager().removeObjects(d);
        List<Boundary> surfaces=new ArrayList<Boundary>();
        for(NamedObject solid:solids)surfaces.addAll(((Region)solid).getBoundaryManager().getBoundaries());
        PartDisplayer geometry=scene.getDisplayerManager().createPartDisplayer(stamp+"_gray_geometry");
        geometry.setRepresentation(representation);geometry.getInputParts().setObjects(surfaces);
        geometry.setColorMode(PartColorMode.CONSTANT);geometry.setDisplayerColor(new DoubleVector(new double[]{.60,.63,.66}));
        geometry.setOpacity(number("geometry_opacity"));geometry.setSurface(true);geometry.setMesh(false);
        geometry.setOutline(false);geometry.setFeatures(false);geometry.setSmoothShade(true);
        boolean displayClip=request.containsKey("streamline_display_clip.minimum_m");
        Part displayedStream=stream;Map<String,Object> clipInfo=map("enabled",displayClip);
        StreamDisplayer lines=null;Displayer shown;ScalarDisplayQuantity q;Legend legend;
        if(displayClip) {
            if(!get("stream_mode").equals("lines"))throw new IllegalArgumentException("Streamline display threshold requires LINES mode");
            double[] clipOrigin=vector("streamline_display_clip.origin_m"),clipNormal=vector("streamline_display_clip.normal");
            double clipMin=number("streamline_display_clip.minimum_m"),clipMax=number("streamline_display_clip.maximum_m");
            String[] terms=new String[3];
            for(int i=0;i<3;i++)terms[i]="(($$Position["+i+"]-("+clipOrigin[i]+"))*("+clipNormal[i]+"))";
            UserFieldFunction signedDistance=thermalField(stamp+"_stream_display_distance",
                terms[0]+"+"+terms[1]+"+"+terms[2],Dimensions.Builder().length(1).build());
            ThresholdPart clipped=thermalThreshold(Arrays.asList(stream),signedDistance,clipMin,clipMax,
                sim.getUnitsManager().getUnits("m"),stamp+"_display_streamlines");
            displayedStream=clipped;
            ScalarDisplayer clippedLines=scene.getDisplayerManager().createScalarDisplayer(stamp+"_clipped_3d_streamlines");
            clippedLines.setRepresentation(representation);clippedLines.getInputParts().setObjects(clipped);
            clippedLines.setFillMode(ScalarFillMode.NODE_SMOOTH);clippedLines.setDisplayMeshBoolean(false);
            clippedLines.setLighting(new DoubleVector(new double[]{1,0,0}));shown=clippedLines;
            q=clippedLines.getScalarDisplayQuantity();legend=clippedLines.getLegend();
            clipInfo=map("enabled",true,"integration_part",name(stream),"displayed_part",name(clipped),
                "displayed_part_class",clipped.getClass().getName(),"displayed_part_input_parts",names(clipped.getInputPartsCollection()),
                "field_function",signedDistance.getFunctionName(),"definition",signedDistance.getDefinition(),
                "origin_m",clipOrigin,"normal",clipNormal,"range_m",clipped.getRange(),"units",clipped.getUnits().getSuffix(),
                "mode",clipped.getModeEnum().toString(),"geometry_uses_original_scene_clip_only",true,
                "full_trajectory_samples_unclipped",true,
                "note","Native display-only signed laboratory distance threshold of the original StreamPart; retains original trajectory geometry inside the interval, does not compress or reintegrate paths.");
        } else {
            lines=scene.getDisplayerManager().createStreamDisplayer(stamp+"_3d_streamlines");
            lines.setRepresentation(representation);lines.getInputParts().setObjects(stream);
            lines.setMode(get("stream_mode").equals("tubes")?StreamDisplayerMode.TUBES:StreamDisplayerMode.LINES);
            lines.setWidth(number("tube_diameter_m"));
            lines.getStreamMarkerSettings().setShowStartPoints(false);lines.getStreamMarkerSettings().setShowEndPoints(false);
            lines.getStreamMarkerSettings().getStreamIntermediateMarkerOption().setSelected(StreamIntermediateMarkerOption.Type.NONE);
            lines.setColorMode(StreamColorMode.SCALAR);shown=lines;
            q=lines.getScalarDisplayQuantity();legend=lines.getLegend();
        }
        shown.setLineWidth(number("line_width"));shown.setSmoothShade(true);
        double[] colors=vector("color_range");q.setFieldFunction(speed);q.setUnits(sim.getUnitsManager().getUnits("m/s"));
        q.setAutoRange(false);q.setRangeMin(colors[0]);q.setRangeMax(colors[1]);
        LookupTable lut=customColors(stamp+"_speed_RGB",new double[]{0,.12,.16,.55,.25,0,.65,1,.5,0,.8,.25,.75,1,.88,0,1,.9,.10,.05});
        legend.setLookupTable(lut);legend.setLevels(256);legend.setNumberOfLabels(6);
        legend.setFontObject(new java.awt.Font("Times New Roman",java.awt.Font.PLAIN,18));legend.setColorOfText(java.awt.Color.BLACK);
        legend.setShadow(false);legend.setVisible(true);legend.setWidth(.42);legend.setPositionCoordinate(new DoubleVector(new double[]{.33,.04}));
        scene.setBackgroundColorMode(BackgroundColorMode.SOLID);scene.getSolidBackgroundColor().setColor(new DoubleVector(new double[]{1,1,1}));scene.setAxesVisible(true);
        for(AnnotationProp a:scene.getAnnotationPropManager().getObjects())a.setVisible(false);
        double[][] origins={{bounds[0],0,0},{bounds[1],0,0},{0,bounds[2],0},{0,bounds[3],0},{0,0,bounds[4]},{0,0,bounds[5]}};
        double[][] normals={{1,0,0},{-1,0,0},{0,1,0},{0,-1,0},{0,0,1},{0,0,-1}};
        List<Object> planes=new ArrayList<Object>();
        for(int i=0;i<6;i++) {
            ClipPlane cp=scene.getPlaneManager().getClipPlane(i);cp.setOrigin(new DoubleVector(origins[i]));
            cp.setNormal(new DoubleVector(normals[i]));cp.setEnabled(true);
            planes.add(map("origin_m",cp.getOrigin(),"normal",cp.getNormal(),"enabled",cp.getEnabled()));
        }
        geometry.setIgnoreClip(false);shown.setIgnoreClip(false);
        CurrentView view=scene.getCurrentView();view.setProjectionModeToParallel();
        view.setFocalPoint(new DoubleVector(vector("camera_center_m")));view.setPosition(new DoubleVector(vector("camera_position_m")));
        view.setViewUp(new DoubleVector(vector("camera_up")));view.setParallelScale(number("parallel_scale_m"));
        nativeStreamPng(scene,"streamlines.png");
        if(explicitSeeds)verifyExplicitTrajectorySeeds(stream,exactSeeds,speed,representation,stamp);
        if(displayClip)exportDisplayStreamlineSamples(displayedStream,speed,representation,stamp);
        if(explicitSeeds||request.containsKey("wall_heat_transfer.bulk_section_z_m")) {
            legend.setVisible(false);scene.setAxesVisible(false);nativeStreamPng(scene,"streamlines_panel.png");
            legend.setVisible(true);scene.setAxesVisible(true);
        }
        if(bool("pure_lines")) {
            geometry.setOpacity(0);if(lines!=null)lines.setMode(StreamDisplayerMode.LINES);nativeStreamPng(scene,"streamlines_only.png");
            geometry.setOpacity(number("geometry_opacity"));if(lines!=null)lines.setMode(get("stream_mode").equals("tubes")?StreamDisplayerMode.TUBES:StreamDisplayerMode.LINES);
        }
        result.put("streamline",map("class",stream.getClass().getName(),"field_function",stream.getFieldFunction().getFunctionName(),
            "solver",stream.getSolverEnum().toString(),"direction",integrator.getDirectionEnum().toString(),
            "input_regions",names(stream.getInputPartsCollection()),"seed_mode",stream.getModeEnum().toString(),
            "seed_sources",names(stream.getSourceSeed().getSeedParts().getObjects()),"seed_grid",new int[]{stream.getSourceSeed().getNGridPoints().get(0),stream.getSourceSeed().getNGridPoints().get(1)},
            "seed_origin_m",seed.getOrigin(),"seed_normal",seed.getOrientation(),"seed_bounds_m",seedBounds,"seed_roi_definition",roi.getDefinition(),
            "max_propagation_m",integrator.getMaxPropagation(),"maximum_steps",integrator.getMaximumNumberOfSteps(),
            "note","Integrates full original 3D Velocity in complete fluid regions; seed box restricts seeds only, display box restricts scene display only."));
        Map<String,Object> streamInfo=(Map<String,Object>)result.get("streamline");
        streamInfo.put("seed_strategy",explicitSeeds?"explicit_laboratory_points":"mesh_vertices_on_bounded_plane");
        streamInfo.put("plane_and_box_used_for_seeding",!explicitSeeds);
        if(explicitSeeds) {
            streamInfo.put("explicit_seed_points",seedReadback);streamInfo.put("explicit_seed_count",exactSeeds.size());
            streamInfo.put("native_on_ratio",stream.getSourceSeed().getOnRatio());
            streamInfo.put("explicit_seed_note","One native PointPart per requested laboratory coordinate; all validated in selected fluid inputs; no mesh-vertex seed replacement or silent point omission. Plane/box seed metadata is inactive.");
        }
        result.put("scene",map("stream_mode",lines!=null?lines.getModeEnum().toString():"LINES","representation",shown.getRepresentation().getPresentationName(),
            "streamline_displayer_class",shown.getClass().getName(),"streamline_display_clip",clipInfo,
            "displayed_streamline_part",name(displayedStream),"displayed_streamline_part_class",displayedStream.getClass().getName(),
            "display_bounds_m",bounds,"clip_planes",planes,"geometry_opacity",geometry.getOpacity(),"solid_regions",names(solids),
            "speed_field",q.getFieldFunction().getFunctionName(),"speed_definition",speed.getDefinition(),"speed_units",q.getUnits().getSuffix(),
            "color_range",colors,"color_map",colorMap(lut),"camera_position_m",view.getPosition(),"camera_center_m",view.getFocalPoint(),
            "camera_up",view.getViewUp(),"parallel_scale_m",view.getParallelScale().getScale().getSIValue(),
            "requested_camera_position_m",vector("camera_position_m"),"requested_camera_center_m",vector("camera_center_m"),
            "requested_camera_up",vector("camera_up"),"requested_parallel_scale_m",number("parallel_scale_m"),
            "tube_diameter_m",lines!=null?lines.getWidth():number("tube_diameter_m"),"line_width",shown.getLineWidth(),
            "width",integer("width"),"height",integer("height")));
        if(request.containsKey("export_geometry_context")&&bool("export_geometry_context"))
            result.put("geometry_context",exportGeometryContext(scene,geometry,shown,legend,planes));
        if(bool("export_trajectory_samples"))exportTrajectorySamples(stream,speed,representation,stamp);
        if(request.containsKey("wall_heat_transfer.bulk_section_z_m"))wallHeatTransfer(fluids,solids,representation,stamp);
        result.put("no_save",true);writeJson(new File(output,"streamline_metadata.json"),result);artifacts.add("streamline_metadata.json");
    }

    private void validateExplicitSeeds(List<NamedObject> points,FieldFunction speed,Representation representation,String stamp) throws Exception {
        FieldFunction distance=sim.getFieldFunctionManager().getFunction("WallDistance");
        if(distance==null)throw new IllegalStateException("WallDistance required for exact fluid seed validation");
        XyzInternalTable table=sim.getTableManager().createTable(XyzInternalTable.class);table.setPresentationName(stamp+"_explicit_seed_probe");
        table.getParts().setObjects(points);table.setRepresentation(representation);
        table.setCoordinateSystem(sim.getCoordinateSystemManager().getLabCoordinateSystem());
        table.setExtractVertexData(true);table.setFieldFunctions(new NeoObjectVector(new Object[]{speed,distance}));table.extract();
        if(table.getColumnCount()!=5)throw new IllegalStateException("Native explicit seed probe must have speed, wall distance and laboratory XYZ");
        List<String> headers=new ArrayList<String>(),units=new ArrayList<String>();
        for(int c=0;c<5;c++) {
            table.getColumnDescriptorForColumn(c).setUnits(sim.getUnitsManager().getUnits(c==0?"m/s":"m"));
            headers.add(table.getColumnName(c));units.add(table.getColumnDescriptorForColumn(c).getUnits().getSuffix());
        }
        File file=new File(output,"explicit_seed_probe.csv");table.export(file.getAbsolutePath(),",");artifacts.add(file.getName());
        List<Object> samples=new ArrayList<Object>(),errors=new ArrayList<Object>();boolean[] matched=new boolean[points.size()];int rows=0;
        try(BufferedReader reader=new BufferedReader(new InputStreamReader(new FileInputStream(file),StandardCharsets.UTF_8))) {
            reader.readLine();String line;
            while((line=reader.readLine())!=null) {
                if(line.trim().isEmpty())continue;rows++;String[] cells=line.split(",",-1);
                if(cells.length!=5)throw new IOException("Malformed native explicit seed probe CSV");
                double[] v=new double[5];for(int c=0;c<5;c++)v[c]=Double.parseDouble(cells[c].replace("\"","").trim());
                int found=-1;
                if(Double.isFinite(v[2])&&Double.isFinite(v[3])&&Double.isFinite(v[4])) {
                    for(int i=0;i<points.size();i++) {
                        DoubleVector xyz=((PointPart)points.get(i)).getPoint();double error=0;
                        for(int c=0;c<3;c++)error=Math.max(error,Math.abs(xyz.get(c)-v[c+2]));
                        if(error<=1e-9){found=i;break;}
                    }
                }
                boolean valid=found>=0&&!matched[found]&&Double.isFinite(v[0])&&v[0]>0&&Double.isFinite(v[1])&&v[1]>1e-6;
                if(found>=0)matched[found]=true;
                samples.add(map("id",found,"valid",valid,"speed_m_s",Double.isFinite(v[0])?v[0]:null,
                    "wall_distance_m",Double.isFinite(v[1])?v[1]:null,
                    "xyz_m",Double.isFinite(v[2])&&Double.isFinite(v[3])&&Double.isFinite(v[4])?new double[]{v[2],v[3],v[4]}:null));
                if(!valid)errors.add(map("row",rows,"id",found,"reason","Missing, duplicate, shifted, non-finite, zero-speed or near-wall point"));
            }
        }
        for(int i=0;i<matched.length;i++)if(!matched[i])errors.add(map("id",i,"reason","Requested explicit point absent from native fluid probe"));
        if(rows!=points.size()||rows!=table.getRowCount())errors.add(map("reason","Native row count differs from requested point count","native_rows",table.getRowCount(),"requested",points.size(),"csv_rows",rows));
        Map<String,Object> probe=map("file",file.getName(),"requested_count",points.size(),"native_rows",table.getRowCount(),"valid",errors.isEmpty(),
            "headers",headers,"column_units",units,"coordinate_tolerance_m",1e-9,"minimum_wall_distance_m",1e-6,
            "method","Native PointPart in selected fluid inputs, original speed and WallDistance; laboratory XYZ checked against explicit coordinates without mesh-vertex snapping",
            "samples",samples,"errors",errors);
        result.put("explicit_seed_probe",probe);writeJson(new File(output,"explicit_seed_probe_metadata.json"),probe);artifacts.add("explicit_seed_probe_metadata.json");
        if(!errors.isEmpty())throw new IllegalStateException("Explicit seed verification failed; no point is silently dropped. Inspect explicit_seed_probe_metadata.json");
        sim.println("STARCCM_MCP_EXPLICIT_SEEDS_VALID "+points.size());
    }

    private void verifyExplicitTrajectorySeeds(StreamPart stream,List<NamedObject> points,FieldFunction speed,Representation representation,String stamp) throws Exception {
        // On Ratio is an automatically recomputed available/max-points ratio. It
        // is read back as evidence, never used as a substitute for actual seeds.
        int ratio=stream.getSourceSeed().getOnRatio();
        result.put("explicit_seed_source_readback",map("native_on_ratio",ratio,"point_count",points.size(),
            "randomize",stream.getSourceSeed().getRandom(),"seed_sources",names(stream.getSourceSeed().getSeedParts().getObjects()),
            "grid",new int[]{stream.getSourceSeed().getNGridPoints().get(0),stream.getSourceSeed().getNGridPoints().get(1)}));
        sim.println("STARCCM_MCP_EXPLICIT_SOURCE_READBACK native_on_ratio="+ratio+" points="+points.size());
        XyzInternalTable table=sim.getTableManager().createTable(XyzInternalTable.class);table.setPresentationName(stamp+"_explicit_seed_trajectories");
        table.getParts().setObjects(stream);table.setRepresentation(representation);
        table.setCoordinateSystem(sim.getCoordinateSystemManager().getLabCoordinateSystem());table.setExtractVertexData(true);
        table.setFieldFunctions(new NeoObjectVector(new Object[]{speed}));table.extract();
        if(table.getColumnCount()!=4)throw new IllegalStateException("Native explicit-seed trajectory table must have original speed and XYZ");
        for(int c=0;c<4;c++)table.getColumnDescriptorForColumn(c).setUnits(sim.getUnitsManager().getUnits(c==0?"m/s":"m"));
        File file=new File(output,"explicit_seed_trajectories.csv");table.export(file.getAbsolutePath(),",");artifacts.add(file.getName());
        double[][] requested=new double[points.size()][3];double[] nearest2=new double[points.size()];Arrays.fill(nearest2,Double.POSITIVE_INFINITY);
        for(int i=0;i<points.size();i++){DoubleVector xyz=((PointPart)points.get(i)).getPoint();for(int c=0;c<3;c++)requested[i][c]=xyz.get(c);}
        int rows=0;boolean finite=true;
        try(BufferedReader reader=new BufferedReader(new InputStreamReader(new FileInputStream(file),StandardCharsets.UTF_8))) {
            reader.readLine();String line;
            while((line=reader.readLine())!=null) {
                if(line.trim().isEmpty())continue;String[] cells=line.split(",",-1);if(cells.length!=4)throw new IOException("Malformed native explicit-seed trajectory CSV");
                double[] values=new double[4];for(int c=0;c<4;c++){values[c]=Double.parseDouble(cells[c].replace("\"","").trim());finite&=Double.isFinite(values[c]);}
                if(!Double.isFinite(values[0])||!Double.isFinite(values[1])||!Double.isFinite(values[2])||!Double.isFinite(values[3]))continue;
                rows++;
                for(int i=0;i<points.size();i++) {
                    double squared=0;for(int c=0;c<3;c++){double difference=values[c+1]-requested[i][c];squared+=difference*difference;}
                    if(squared<nearest2[i])nearest2[i]=squared;
                }
            }
        }
        final double tolerance=1e-8;List<Object> matches=new ArrayList<Object>(),missing=new ArrayList<Object>();double maxDistance=0;
        for(int i=0;i<points.size();i++) {
            double distance=Math.sqrt(nearest2[i]);boolean hit=Double.isFinite(distance)&&distance<=tolerance;
            matches.add(map("id",i,"requested_xyz_m",requested[i],"trajectory_vertex_within_tolerance",hit,
                "nearest_trajectory_vertex_distance_m",Double.isFinite(distance)?distance:null));
            if(!hit)missing.add(i);if(Double.isFinite(distance))maxDistance=Math.max(maxDistance,distance);
        }
        boolean valid=finite&&rows==table.getRowCount()&&rows>0&&missing.isEmpty();
        Map<String,Object> info=map("valid",valid,"file",file.getName(),"native_rows",table.getRowCount(),"finite_rows",rows,
            "native_on_ratio",ratio,"point_count",points.size(),"coordinate_tolerance_m",tolerance,"all_finite",finite,
            "maximum_nearest_seed_distance_m",maxDistance,"seed_matches",matches,"missing_seed_ids",missing,
            "method","Each requested PointPart coordinate must occur in actual native StreamPart vertices. OnRatio is recorded as a native automatic ratio, not assumed equal to one. Vertex rows do not encode independent paths or flow rate.");
        result.put("explicit_seed_trajectory_check",info);writeJson(new File(output,"explicit_seed_trajectory_check.json"),info);artifacts.add("explicit_seed_trajectory_check.json");
        sim.println("STARCCM_MCP_EXPLICIT_SEED_TRAJECTORY_CHECK valid="+valid+" points="+points.size()+" missing="+missing.size()+" native_on_ratio="+ratio);
        if(!valid)throw new IllegalStateException("Not every fixed seed appears in the native trajectories; inspect explicit_seed_trajectory_check.json");
    }

    private UserFieldFunction thermalField(String label,String definition,Dimensions dimensions) {
        UserFieldFunction f=sim.getFieldFunctionManager().createFieldFunction();f.setPresentationName(label);f.setFunctionName(label);
        f.getTypeOption().setSelected(FieldFunctionTypeOption.Type.SCALAR);f.setDimensions(dimensions);
        f.setIgnoreBoundaryValues(false);f.setDefinition(definition);return f;
    }

    private double evaluated(Report report) {
        double value=report.monitoredValue();String error=report.getMonitoredErrorLog();
        if(!Double.isFinite(value)||(error!=null&&!error.trim().isEmpty()))
            throw new IllegalStateException("Native report failed: "+name(report)+"; "+error+"; value="+value);
        return value;
    }

    private <T extends ScalarReport> T thermalReport(Class<T> type,FieldFunction field,Collection<? extends NamedObject> parts,Representation representation,String label) {
        T report=sim.getReportManager().createReport(type);report.setPresentationName(label);
        report.setFieldFunction(field);report.getParts().setQuery(null);report.getParts().setObjects(parts);
        report.setRepresentation(representation);report.setSmooth(false);return report;
    }

    private double wallIntegral(FieldFunction field,NamedObject part,Representation rep,String label) {
        return evaluated(thermalReport(SurfaceIntegralReport.class,field,Arrays.asList(part),rep,label));
    }

    private Map<String,Object> thermalRange(FieldFunction field,NamedObject part,Representation rep,String label) {
        return map("minimum_SI",evaluated(thermalReport(MinReport.class,field,Arrays.asList(part),rep,label+"_min")),
                   "maximum_SI",evaluated(thermalReport(MaxReport.class,field,Arrays.asList(part),rep,label+"_max")));
    }

    private ThresholdPart thermalThreshold(Collection<? extends NamedObject> parts,FieldFunction field,double low,double high,Units units,String label) {
        ThresholdPart part=sim.getPartManager().createThresholdPart();part.setPresentationName(label);
        part.setInputPartsCollection(new ArrayList<NamedObject>(parts));part.setFieldFunction(field);
        part.setRange(new DoubleVector(new double[]{low,high}),units);part.setMode(ThresholdMode.BETWEEN_TAG);return part;
    }

    private Units thermalUnits(String unit) {
        return unit.isEmpty()?sim.getUnitsManager().getPreferredUnits(Dimensions.Builder().build()):sim.getUnitsManager().getUnits(unit);
    }

    private void wallHeatTransfer(List<NamedObject> fluids,List<NamedObject> solids,Representation rep,String stamp) throws Exception {
        Dimensions temperature=Dimensions.Builder().temperature(1).build(),length=Dimensions.Builder().length(1).build();
        Dimensions fluxDimensions=Dimensions.Builder().mass(1).time(-3).build();
        Dimensions hDimensions=Dimensions.Builder().mass(1).time(-3).temperature(-1).build();
        Dimensions pressure=Dimensions.Builder().mass(1).length(-1).time(-2).build();
        Dimensions dimensionless=Dimensions.Builder().build();
        List<NamedObject> walls=new ArrayList<NamedObject>();List<Object> interfaces=new ArrayList<Object>();
        for(Interface candidate:sim.getInterfaceManager().getObjects())if(candidate instanceof BoundaryInterface) {
            BoundaryInterface bi=(BoundaryInterface)candidate;InterfaceBoundary a=bi.getInterfaceBoundary0(),b=bi.getInterfaceBoundary1();
            if(a==null||b==null)continue;
            InterfaceBoundary fluid=null,solid=null;
            if(fluids.contains(a.getRegion())&&solids.contains(b.getRegion())){fluid=a;solid=b;}
            if(fluids.contains(b.getRegion())&&solids.contains(a.getRegion())){fluid=b;solid=a;}
            if(fluid!=null) {
                if(walls.contains(fluid))throw new IllegalStateException("Duplicate fluid-side interface");walls.add(fluid);
                interfaces.add(map("interface",name(bi),"fluid_boundary",name(fluid.getRegion())+"/"+name(fluid),
                    "solid_boundary",name(solid.getRegion())+"/"+name(solid),"fluid_class",fluid.getClass().getName()));
            }
        }
        if(walls.isEmpty())throw new IllegalStateException("No real fluid-solid BoundaryInterface between selected regions");
        FieldFunction temp=sim.getFieldFunctionManager().getFunction("Temperature"),nativeFlux=sim.getFieldFunctionManager().getFunction("BoundaryConductionHeatFlux");
        FieldFunction shear=sim.getFieldFunctionManager().getFunction("WallShearStress"),unity=sim.getFieldFunctionManager().getFunction("Unity");
        if(temp==null||nativeFlux==null||shear==null||unity==null)throw new IllegalStateException("Native Temperature/BoundaryConductionHeatFlux/WallShearStress/Unity required");
        double[] zs=vector("wall_heat_transfer.bulk_section_z_m"),tb=new double[zs.length];List<Object> bulk=new ArrayList<Object>();
        try(PrintWriter csv=writer(new File(output,"bulk_temperature.csv"))) {
            csv.println("z_m,Tb_K,section_mass_flow_kg_s,signed_mass_flow_weighting");
            for(int i=0;i<zs.length;i++) {
                PlaneSection section=sim.getPartManager().createPlaneSection();section.setPresentationName(stamp+"_bulk_plane_"+i);
                section.setInputPartsCollection(fluids);section.setOrigin(new DoubleVector(new double[]{0,0,zs[i]}));
                section.setOrientation(new DoubleVector(new double[]{0,0,1}));section.getSingleValue().setValue(0);
                MassFlowAverageReport report=thermalReport(MassFlowAverageReport.class,temp,Arrays.asList(section),rep,stamp+"_bulk_T_"+i);
                report.setSignedMassFlow(false);tb[i]=evaluated(report);
                if(tb[i]<=0)throw new IllegalStateException("Nonpositive bulk absolute temperature");
                MassFlowReport mass=sim.getReportManager().createReport(MassFlowReport.class);mass.setPresentationName(stamp+"_section_mass_"+i);
                mass.getParts().setObjects(section);mass.setRepresentation(rep);double mdot=evaluated(mass);
                if(Math.abs(mdot)<1e-12)throw new IllegalStateException("No through-flow at bulk plane z="+zs[i]);
                csv.println(zs[i]+","+tb[i]+","+mdot+","+report.getSignedMassFlow());
                bulk.add(map("z_m",zs[i],"temperature_K",tb[i],"mass_flow_kg_s",mdot,"signed_mass_flow",report.getSignedMassFlow(),
                    "report",name(report),"field_function",report.getFieldFunction().getFunctionName(),"input_parts",names(report.getParts().getObjects()),
                    "plane_origin_m",section.getOrigin(),"plane_normal",section.getOrientation()));
                sim.println("STARCCM_MCP_BULK_T "+(i+1)+"/"+zs.length+" z="+zs[i]+" Tb="+tb[i]);
            }
        }
        artifacts.add("bulk_temperature.csv");
        String expression=Double.toString(tb[tb.length-1]);
        for(int i=zs.length-2;i>=0;i--) {
            String linear="("+tb[i]+"+(($$Position[2]-("+zs[i]+"))/("+(zs[i+1]-zs[i])+"))*("+(tb[i+1]-tb[i])+"))";
            expression="($$Position[2]<="+zs[i+1]+"?"+linear+":"+expression+")";
        }
        expression="($$Position[2]<="+zs[0]+"?"+tb[0]+":"+expression+")";
        UserFieldFunction bulkT=thermalField(stamp+"_Tb",expression,temperature);
        UserFieldFunction tw=thermalField(stamp+"_Tw","$Temperature",temperature);
        UserFieldFunction q=thermalField(stamp+"_q_into_fluid","-$BoundaryConductionHeatFlux",fluxDimensions);
        UserFieldFunction delta=thermalField(stamp+"_deltaT","$"+tw.getFunctionName()+"-$"+bulkT.getFunctionName(),temperature);
        UserFieldFunction valid=thermalField(stamp+"_h_valid","(abs($"+delta.getFunctionName()+")>1.0?1.0:0.0)",dimensionless);
        // The fallback is internal numerical protection only. Invalid samples never enter h tables/figures/statistics.
        UserFieldFunction h=thermalField(stamp+"_h_bulk","(abs($"+delta.getFunctionName()+")>1.0?$"+q.getFunctionName()+"/$"+delta.getFunctionName()+":0.0)",hDimensions);
        UserFieldFunction tau=thermalField(stamp+"_tau","mag($$WallShearStress)",pressure);
        tw.setPresentationName("Wall static temperature");q.setPresentationName("Heat flux into fluid");bulkT.setPresentationName("Bulk static temperature");
        delta.setPresentationName("Wall minus bulk temperature");valid.setPresentationName("Valid h flag");h.setPresentationName("Wall h relative to bulk");tau.setPresentationName("Wall shear stress magnitude");
        double[] bounds=vector("display_bounds_m");String[] margins=new String[3];double maxHalf=0;
        for(int i=0;i<3;i++) {
            double center=(bounds[2*i]+bounds[2*i+1])/2,half=(bounds[2*i+1]-bounds[2*i])/2;
            margins[i]="(abs($$Position["+i+"]-("+center+"))-"+half+")";maxHalf=Math.max(maxHalf,half);
        }
        UserFieldFunction roi=thermalField(stamp+"_wall_roi","max(max("+margins[0]+","+margins[1]+"),"+margins[2]+")",length);
        ThresholdPart local=thermalThreshold(walls,roi,-maxHalf,0,sim.getUnitsManager().getUnits("m"),stamp+"_wall_local");
        ThresholdPart validWall=thermalThreshold(Arrays.asList(local),valid,.5,1.5,thermalUnits(""),stamp+"_valid_wall_h");
        double fullArea=evaluated(thermalReport(SurfaceIntegralReport.class,unity,walls,rep,stamp+"_full_interface_area"));
        double fullQ=evaluated(thermalReport(SurfaceIntegralReport.class,q,walls,rep,stamp+"_full_interface_heat_into_fluid"));
        if(fullArea<=0||fullQ<=0)throw new IllegalStateException("Fluid-side interface sign/area guard failed: area="+fullArea+" QintoFluid="+fullQ);
        double area=wallIntegral(unity,local,rep,stamp+"_local_area"),validArea=wallIntegral(unity,validWall,rep,stamp+"_valid_area");
        if(area<=0||validArea<=0||validArea>area*(1+1e-8))throw new IllegalStateException("Empty/inconsistent local or valid wall area");
        UserFieldFunction reverse=thermalField(stamp+"_reverse_q","($"+q.getFunctionName()+"<0?1.0:0.0)",dimensionless);
        UserFieldFunction negativeH=thermalField(stamp+"_negative_h","($"+h.getFunctionName()+"<0?1.0:0.0)",dimensionless);
        UserFieldFunction negativeDelta=thermalField(stamp+"_negative_deltaT","($"+delta.getFunctionName()+"<0?1.0:0.0)",dimensionless);
        double[] hRange=vector("wall_heat_transfer.h_range"),tauRange=vector("wall_heat_transfer.shear_range");
        UserFieldFunction hBelow=thermalField(stamp+"_h_below_range","($"+h.getFunctionName()+"<"+hRange[0]+"?1.0:0.0)",dimensionless);
        UserFieldFunction hAbove=thermalField(stamp+"_h_above_range","($"+h.getFunctionName()+">"+hRange[1]+"?1.0:0.0)",dimensionless);
        Map<String,Object> stats=map("area_m2",area,"valid_h_area_m2",validArea,"valid_h_area_fraction",validArea/area,
            "invalid_h_area_m2",Math.max(0,area-validArea),"invalid_h_area_fraction",Math.max(0,1-validArea/area),
            "heat_into_fluid_W",wallIntegral(q,local,rep,stamp+"_local_heat"),
            "h_area_mean_W_m2K",wallIntegral(h,validWall,rep,stamp+"_h_integral")/validArea,
            "tau_area_mean_Pa",wallIntegral(tau,local,rep,stamp+"_tau_integral")/area,
            "reverse_heat_flux_area_fraction",wallIntegral(reverse,local,rep,stamp+"_reverse_q_area")/area,
            "negative_h_valid_area_fraction",wallIntegral(negativeH,validWall,rep,stamp+"_negative_h_area")/validArea,
            "negative_deltaT_area_fraction",wallIntegral(negativeDelta,local,rep,stamp+"_negative_deltaT_area")/area,
            "h_below_color_range_valid_area_fraction",wallIntegral(hBelow,validWall,rep,stamp+"_h_below_range_area")/validArea,
            "h_above_color_range_valid_area_fraction",wallIntegral(hAbove,validWall,rep,stamp+"_h_above_range_area")/validArea,
            "h_range",thermalRange(h,validWall,rep,stamp+"_h_range"),"tau_range",thermalRange(tau,local,rep,stamp+"_tau_range"),
            "wall_temperature_range",thermalRange(tw,local,rep,stamp+"_Tw_range"),"heat_flux_into_fluid_range",thermalRange(q,local,rep,stamp+"_q_range"));
        List<Object> fields=new ArrayList<Object>();
        for(UserFieldFunction f:Arrays.asList(tw,q,bulkT,delta,valid,h,tau,roi))fields.add(map("name",name(f),"function_name",f.getFunctionName(),"definition",f.getDefinition(),"dimensions",f.getDimensions().toString(),"ignore_boundary_values",f.getIgnoreBoundaryValues()));
        Map<String,Object> info=map("interfaces",interfaces,"definition","h_b(x) = -BoundaryConductionHeatFlux(x) / [Temperature_wall(x)-Tb(z)]",
            "bulk_weighting","Native MassFlowAverageReport with Signed Mass Flow=false; weights abs(rho*u dot n), full selected-fluid cross-section",
            "bulk_sections",bulk,"Tb_definition",bulkT.getDefinition(),"interpolation","piecewise linear in global laboratory z [m]; no extrapolation within display ROI",
            "validity","abs(Tw-Tb) > 1 K; only near-zero differences excluded; signed heat flux, temperature difference and h retained",
            "full_interface_area_m2",fullArea,"full_interface_heat_into_fluid_W",fullQ,"local_wall_statistics",stats,"fields",fields,
            "roi_part",name(local),"roi_definition",roi.getDefinition(),"roi_note","Native ThresholdPart of actual fluid-side interface, plus same six scene clip planes; statistics use the same selected native faces",
            "h_range",vector("wall_heat_transfer.h_range"),"shear_range",vector("wall_heat_transfer.shear_range"));
        info.put("raw_wall_samples",thermalTable(local,Arrays.<FieldFunction>asList(tw,q,bulkT,delta,tau,valid),
            new String[]{"K","W/m^2","K","K","Pa",""},rep,stamp,"wall_native_samples.csv",false));
        info.put("valid_h_samples",thermalTable(validWall,Arrays.<FieldFunction>asList(tw,q,bulkT,delta,h,tau),
            new String[]{"K","W/m^2","K","K","W/m^2-K","Pa"},rep,stamp,"wall_h_samples.csv",true));
        info.put("h_scene",thermalImage(validWall,h,vector("wall_heat_transfer.h_range"),"W/m^2-K","wall_h",rep,stamp));
        info.put("shear_scene",thermalImage(local,tau,vector("wall_heat_transfer.shear_range"),"Pa","wall_shear",rep,stamp));
        info.put("h_color_map",((Map)info.get("h_scene")).get("color_map"));info.put("shear_color_map",((Map)info.get("shear_scene")).get("color_map"));
        FieldFunction sourceField=sim.getFieldFunctionManager().getFunction("UserSpecifiedEnergySource");
        if(sourceField!=null)try {
            info.put("solid_heating",map("field_function",sourceField.getFunctionName(),"power_W",evaluated(thermalReport(VolumeIntegralReport.class,sourceField,solids,rep,stamp+"_source_power")),
                "minimum_W_m3",evaluated(thermalReport(MinReport.class,sourceField,solids,rep,stamp+"_source_min")),
                "maximum_W_m3",evaluated(thermalReport(MaxReport.class,sourceField,solids,rep,stamp+"_source_max"))));
        }catch(Exception ex){info.put("solid_heating",map("available",false,"error",ex.toString()));}
        else info.put("solid_heating",map("available",false));
        result.put("wall_heat_transfer",info);writeJson(new File(output,"wall_heat_transfer_metadata.json"),info);artifacts.add("wall_heat_transfer_metadata.json");
        sim.println("STARCCM_MCP_WALL_HEAT_COMPLETE local_area="+area+" valid_fraction="+(validArea/area));
    }

    private Map<String,Object> thermalTable(NamedObject part,List<FieldFunction> fields,String[] fieldUnits,Representation rep,String stamp,String filename,boolean validateH) throws Exception {
        XyzInternalTable table=sim.getTableManager().createTable(XyzInternalTable.class);table.setPresentationName(stamp+"_"+filename.replace('.','_'));
        table.getParts().setObjects(part);table.setRepresentation(rep);table.setCoordinateSystem(sim.getCoordinateSystemManager().getLabCoordinateSystem());
        table.setExtractVertexData(false);table.setFieldFunctions(fields);table.extract();
        int columns=fields.size()+3,rows=table.getRowCount();if(rows<1||table.getColumnCount()!=columns)throw new IllegalStateException("Empty or malformed native wall table");
        List<String> headers=new ArrayList<String>(),units=new ArrayList<String>();
        for(int c=0;c<columns;c++){table.getColumnDescriptorForColumn(c).setUnits(thermalUnits(c<fields.size()?fieldUnits[c]:"m"));headers.add(table.getColumnName(c));units.add(table.getColumnDescriptorForColumn(c).getUnits().getSuffix());}
        File file=new File(output,filename);table.export(file.getAbsolutePath(),",");List<Double> hValues=new ArrayList<Double>();int count=0;
        try(BufferedReader reader=new BufferedReader(new InputStreamReader(new FileInputStream(file),StandardCharsets.UTF_8))) {
            reader.readLine();String line;
            while((line=reader.readLine())!=null){if(line.trim().isEmpty())continue;String[] cells=line.split(",",-1);if(cells.length!=columns)throw new IOException("Native wall CSV column count mismatch");
                double[] values=new double[columns];for(int c=0;c<columns;c++){values[c]=Double.parseDouble(cells[c].replace("\"","").trim());if(!Double.isFinite(values[c]))throw new IOException("Nonfinite native wall sample");}
                if(validateH){if(Math.abs(values[3])<=1)throw new IOException("Invalid deltaT leaked into native valid-h table");
                    if(Math.abs(values[4]-values[1]/values[3])>1e-7*Math.max(1,Math.abs(values[4])))throw new IOException("Native h identity failed");hValues.add(values[4]);}
                count++;
            }
        }
        if(count!=rows)throw new IOException("Native wall table row count mismatch");artifacts.add(filename);
        Map<String,Object> metadata=map("file",filename,"native_rows",rows,"headers",headers,"column_units",units,"extract_vertex_data",table.getExtractVertexData(),
            "input_part",name(part),"coordinate_system",table.getCoordinateSystem().getPresentationName(),"weighting_note","Face sample rows are not equal-area samples; use native surface integrals for area means");
        if(validateH){Collections.sort(hValues);metadata.put("h_face_sample_p99_W_m2K",hValues.get((int)Math.floor(.99*(hValues.size()-1))));metadata.put("percentile_note","Unweighted percentile of native face samples; not area-weighted");}
        return metadata;
    }

    private Map<String,Object> thermalImage(NamedObject part,FieldFunction field,double[] range,String unit,String basename,Representation rep,String stamp) throws Exception {
        Scene scene=createScalarScene(stamp+"_"+basename);ScalarDisplayer scalar=null;
        for(DisplayerBase d:scene.getDisplayerManager().getObjects())if(d instanceof ScalarDisplayer){scalar=(ScalarDisplayer)d;break;}
        if(scalar==null)throw new IllegalStateException("Native scalar displayer missing");
        for(DisplayerBase d:new ArrayList<DisplayerBase>(scene.getDisplayerManager().getObjects()))if(d!=scalar)scene.getDisplayerManager().removeObjects(d);
        scalar.setRepresentation(rep);scalar.getInputParts().setObjects(part);scalar.setFillMode(ScalarFillMode.NODE_SMOOTH);
        scalar.setDisplayMeshBoolean(false);scalar.setLighting(new DoubleVector(new double[]{1,0,0}));scalar.setIgnoreClip(false);
        ScalarDisplayQuantity quantity=scalar.getScalarDisplayQuantity();quantity.setFieldFunction(field);quantity.setUnits(sim.getUnitsManager().getUnits(unit));
        quantity.setAutoRange(false);quantity.setRangeMin(range[0]);quantity.setRangeMax(range[1]);
        double[] controls=basename.equals("wall_h")?
            new double[]{0,.001,.000,.014,.2,.258,.039,.405,.4,.578,.148,.404,.6,.865,.317,.226,.8,.988,.646,.040,1,.988,.998,.645}:
            new double[]{0,.267,.005,.329,.25,.230,.322,.546,.5,.128,.567,.551,.75,.369,.789,.383,1,.993,.906,.144};
        LookupTable colors=customColors(stamp+"_"+basename+"_RGB",controls);
        Legend legend=scalar.getLegend();legend.setLookupTable(colors);legend.setLevels(256);legend.setNumberOfLabels(6);legend.setFontObject(new java.awt.Font("Times New Roman",java.awt.Font.PLAIN,18));
        legend.setColorOfText(java.awt.Color.BLACK);legend.setShadow(false);legend.setWidth(.42);legend.setPositionCoordinate(new DoubleVector(new double[]{.33,.04}));legend.setVisible(true);
        scene.setBackgroundColorMode(BackgroundColorMode.SOLID);scene.getSolidBackgroundColor().setColor(new DoubleVector(new double[]{1,1,1}));scene.setAxesVisible(true);
        for(AnnotationProp a:scene.getAnnotationPropManager().getObjects())a.setVisible(false);
        double[] bounds=vector("display_bounds_m");double[][] origins={{bounds[0],0,0},{bounds[1],0,0},{0,bounds[2],0},{0,bounds[3],0},{0,0,bounds[4]},{0,0,bounds[5]}};
        double[][] normals={{1,0,0},{-1,0,0},{0,1,0},{0,-1,0},{0,0,1},{0,0,-1}};List<Object> planes=new ArrayList<Object>();
        for(int i=0;i<6;i++){ClipPlane cp=scene.getPlaneManager().getClipPlane(i);cp.setOrigin(new DoubleVector(origins[i]));cp.setNormal(new DoubleVector(normals[i]));cp.setEnabled(true);planes.add(map("origin_m",cp.getOrigin(),"normal",cp.getNormal(),"enabled",cp.getEnabled()));}
        CurrentView view=scene.getCurrentView();view.setProjectionModeToParallel();view.setFocalPoint(new DoubleVector(vector("camera_center_m")));
        view.setPosition(new DoubleVector(vector("camera_position_m")));view.setViewUp(new DoubleVector(vector("camera_up")));view.setParallelScale(number("parallel_scale_m"));
        nativeStreamPng(scene,basename+".png");legend.setVisible(false);scene.setAxesVisible(false);nativeStreamPng(scene,basename+"_panel.png");
        return map("field_function",field.getFunctionName(),"units",quantity.getUnits().getSuffix(),"fill_mode",scalar.getFillModeEnum().toString(),
            "color_range",range,"color_map",colorMap(colors),"clip_planes",planes,"display_bounds_m",bounds,
            "camera_position_m",view.getPosition(),"camera_center_m",view.getFocalPoint(),"camera_up",view.getViewUp(),"parallel_scale_m",view.getParallelScale().getScale().getSIValue());
    }

    private void nativeStreamPng(Scene scene,String filename) throws IOException {
        scene.refreshSceneAndWait();File png=new File(output,filename);scene.printAndWait(png.getAbsolutePath(),1,integer("width"),integer("height"));
        if(!png.isFile()||png.length()<100)throw new IOException("Native streamline PNG missing: "+filename);
        artifacts.add(filename);sim.println("STARCCM_MCP_3D_PNG "+filename);
    }

    private double[] triple(DoubleVector value) {
        return new double[]{value.get(0),value.get(1),value.get(2)};
    }

    private Map<String,Object> exportGeometryContext(Scene scene,PartDisplayer geometry,Displayer streamlines,Legend legend,List<Object> planes) throws IOException {
        if(geometry.getInputParts().getObjects().isEmpty())throw new IllegalStateException("Native geometry context has no solid boundary inputs");
        double geometryOpacity=geometry.getOpacity(),lineOpacity=streamlines.getOpacity();
        boolean legendVisible=legend.getVisible(),axesVisible=scene.getAxesVisible();
        CurrentView view=scene.getCurrentView();
        double[] position=triple(view.getPosition()),center=triple(view.getFocalPoint()),up=triple(view.getViewUp());
        double scale=view.getParallelScale().getScale().getSIValue();
        Map<String,Object> info=null;
        try {
            geometry.setOpacity(1);streamlines.setOpacity(0);legend.setVisible(false);scene.setAxesVisible(false);
            nativeStreamPng(scene,"geometry_only.png");
            info=map("enabled",true,"file","geometry_only.png","source_scene",name(scene),
                "geometry_displayer",name(geometry),"geometry_input_parts",names(geometry.getInputParts().getObjects()),
                "representation",geometry.getRepresentation().getPresentationName(),"geometry_opacity",geometry.getOpacity(),
                "geometry_color",geometry.getDisplayerColor(),"geometry_ignore_clip",geometry.getIgnoreClip(),
                "streamline_displayer",name(streamlines),"streamline_opacity",streamlines.getOpacity(),
                "legend_visible",legend.getVisible(),"axes_visible",scene.getAxesVisible(),
                "display_bounds_m",vector("display_bounds_m"),"clip_planes",planes,
                "camera_position_m",triple(view.getPosition()),"camera_center_m",triple(view.getFocalPoint()),
                "camera_up",triple(view.getViewUp()),"parallel_scale_m",view.getParallelScale().getScale().getSIValue(),
                "width",integer("width"),"height",integer("height"),
                "scope","Native opaque solid-boundary context only, no scalar flow quantity. Uses the original geometry, camera and scene clip planes; does not change or reconstruct streamline data.");
        } finally {
            geometry.setOpacity(geometryOpacity);streamlines.setOpacity(lineOpacity);
            legend.setVisible(legendVisible);scene.setAxesVisible(axesVisible);
            view.setFocalPoint(new DoubleVector(center));view.setPosition(new DoubleVector(position));
            view.setViewUp(new DoubleVector(up));view.setParallelScale(scale);
        }
        info.put("restored_state",map("geometry_opacity",geometry.getOpacity(),"streamline_opacity",streamlines.getOpacity(),
            "legend_visible",legend.getVisible(),"axes_visible",scene.getAxesVisible(),
            "camera_position_m",triple(view.getPosition()),"camera_center_m",triple(view.getFocalPoint()),
            "camera_up",triple(view.getViewUp()),"parallel_scale_m",view.getParallelScale().getScale().getSIValue()));
        return info;
    }

    private void exportTrajectorySamples(StreamPart stream,FieldFunction speed,Representation representation,String stamp) throws IOException {
        XyzInternalTable table=sim.getTableManager().createTable(XyzInternalTable.class);table.setPresentationName(stamp+"_vertices");
        table.getParts().setObjects(stream);table.setRepresentation(representation);table.setCoordinateSystem(sim.getCoordinateSystemManager().getLabCoordinateSystem());
        table.setExtractVertexData(true);table.setFieldFunctions(new NeoObjectVector(new Object[]{speed}));table.extract();
        if(table.getColumnCount()!=4||table.getRowCount()<2)throw new IllegalStateException("No native 3D streamline vertices");
        List<String> headers=new ArrayList<String>(),units=new ArrayList<String>();
        for(int c=0;c<4;c++) {
            table.getColumnDescriptorForColumn(c).setUnits(sim.getUnitsManager().getUnits(c==0?"m/s":"m"));
            headers.add(table.getColumnName(c));units.add(table.getColumnDescriptorForColumn(c).getUnits().getSuffix());
        }
        File csv=new File(output,"trajectory_samples.csv");table.export(csv.getAbsolutePath(),",");
        if(!csv.isFile()||csv.length()<40)throw new IOException("Native streamline table export missing");
        result.put("trajectory_samples",map("file","trajectory_samples.csv","native_rows",table.getRowCount(),"headers",headers,
            "column_units",units,"coordinate_system",table.getCoordinateSystem().getPresentationName(),"extract_vertex_data",table.getExtractVertexData(),
            "scope","All integrated native streamline vertices, including outside the scene clip box; rows are not independent seeds or connected-path identifiers."));
        artifacts.add("trajectory_samples.csv");
    }

    private void exportDisplayStreamlineSamples(Part displayed,FieldFunction speed,Representation representation,String stamp) throws IOException {
        XyzInternalTable table=sim.getTableManager().createTable(XyzInternalTable.class);table.setPresentationName(stamp+"_display_vertices");
        table.getParts().setObjects(displayed);table.setRepresentation(representation);
        table.setCoordinateSystem(sim.getCoordinateSystemManager().getLabCoordinateSystem());
        table.setExtractVertexData(true);table.setFieldFunctions(new NeoObjectVector(new Object[]{speed}));table.extract();
        if(table.getColumnCount()!=4||table.getRowCount()<2)throw new IllegalStateException("No native display-threshold streamline vertices");
        List<String> headers=new ArrayList<String>(),units=new ArrayList<String>();
        for(int c=0;c<4;c++) {
            table.getColumnDescriptorForColumn(c).setUnits(sim.getUnitsManager().getUnits(c==0?"m/s":"m"));
            headers.add(table.getColumnName(c));units.add(table.getColumnDescriptorForColumn(c).getUnits().getSuffix());
        }
        File file=new File(output,"display_streamline_samples.csv");table.export(file.getAbsolutePath(),",");
        if(!file.isFile()||file.length()<40)throw new IOException("Native display streamline CSV missing");
        Map<String,Object> info=map("file",file.getName(),"native_rows",table.getRowCount(),"headers",headers,
            "column_units",units,"coordinate_system",table.getCoordinateSystem().getPresentationName(),
            "extract_vertex_data",table.getExtractVertexData(),"displayed_part",name(displayed),"displayed_part_class",displayed.getClass().getName(),
            "scope","Native ThresholdPart vertices after the display-only signed-distance interval; may still lie outside the six scene clip planes. Full original StreamPart tables remain unfiltered.");
        result.put("display_streamline_samples",info);artifacts.add(file.getName());
        sim.println("STARCCM_MCP_DISPLAY_STREAMLINE_SAMPLES rows="+table.getRowCount());
    }

    private void exportVectorSamples(List<NamedObject> regions,String stamp) throws IOException {
        double[] center=vector("camera_center_m"),origin=vector("origin_m"),normal=vector("normal"),up=vector("camera_up");
        double centerOffset=0,upNormal=0;
        for(int i=0;i<3;i++){centerOffset+=(center[i]-origin[i])*normal[i];upNormal+=up[i]*normal[i];}
        double upLength=0;
        for(int i=0;i<3;i++){center[i]-=centerOffset*normal[i];up[i]-=upNormal*normal[i];upLength+=up[i]*up[i];}
        upLength=Math.sqrt(upLength);for(int i=0;i<3;i++)up[i]/=upLength;
        double[] right=new double[]{up[1]*normal[2]-up[2]*normal[1],up[2]*normal[0]-up[0]*normal[2],up[0]*normal[1]-up[1]*normal[0]};
        double width=number("camera_width_m"),height=width*integer("height")/integer("width");
        double[] corner=new double[3],point1=new double[3],point2=new double[3],point3=new double[3];
        double[][] bounds=new double[3][2];
        for(int i=0;i<3;i++) {
            corner[i]=center[i]-.5*width*right[i]-.5*height*up[i];
            point1[i]=corner[i]+width*right[i];point2[i]=corner[i]+height*up[i];point3[i]=point1[i]+point2[i]-corner[i];
            bounds[i][0]=Math.min(Math.min(corner[i],point1[i]),Math.min(point2[i],point3[i]));
            bounds[i][1]=Math.max(Math.max(corner[i],point1[i]),Math.max(point2[i],point3[i]));
        }
        int columns=integer("sample_columns"),rows=integer("sample_rows");
        PlaneProbePart probe=sim.getPartManager().createPlaneProbePart();probe.setPresentationName(stamp+"_vector_samples");
        probe.setInputPartsCollection(regions);probe.setCoordinateSystem(sim.getCoordinateSystemManager().getLabCoordinateSystem());
        probe.setOrigin(new DoubleVector(corner));probe.setPoint1(new DoubleVector(point1));probe.setPoint2(new DoubleVector(point2));
        // Native PlaneProbe resolutions are subdivisions, not numbers of nodes.
        probe.setXResolution(columns-1);probe.setYResolution(rows-1);
        List<FieldFunction> fields=new ArrayList<FieldFunction>();
        List<Object> definitions=new ArrayList<Object>();
        for(int i=0;i<3;i++) {
            UserFieldFunction component=field(stamp+"_sample_velocity_"+i,"$$Velocity["+i+"]",false);
            component.setPresentationName("Quiver_U"+"xyz".charAt(i));fields.add(component);
            definitions.add(map("name",component.getPresentationName(),"function_name",component.getFunctionName(),"definition",component.getDefinition()));
        }
        FieldFunction distance=sim.getFieldFunctionManager().getFunction("WallDistance");
        if(distance==null)throw new IllegalStateException("WallDistance required for the fixed vector sample export");
        fields.add(distance);
        XyzInternalTable table=sim.getTableManager().createTable(XyzInternalTable.class);table.setPresentationName(stamp+"_vector_sample_table");
        table.getParts().setQuery(null);table.getParts().setObjects(probe);
        table.setRepresentation((Representation)sim.getRepresentationManager().getObject("Volume Mesh"));
        table.setCoordinateSystem(sim.getCoordinateSystemManager().getLabCoordinateSystem());table.setExtractVertexData(true);table.setFieldFunctions(fields);
        table.extract();
        if(table.getColumnCount()!=7)throw new IllegalStateException("Native vector sample table must contain four fields and laboratory X/Y/Z coordinates");
        Units velocityUnits=sim.getUnitsManager().getUnits("m/s"),lengthUnits=sim.getUnitsManager().getUnits("m");
        for(int c=0;c<7;c++)table.getColumnDescriptorForColumn(c).setUnits(c<3?velocityUnits:lengthUnits);
        List<String> headers=new ArrayList<String>(),units=new ArrayList<String>();
        for(int c=0;c<7;c++){headers.add(table.getColumnName(c));units.add(table.getColumnDescriptorForColumn(c).getUnits().getSuffix());}
        int nativeRows=table.getRowCount(),csvRows=0,finiteRows=0;
        File csv=new File(output,"vector_samples.csv");table.export(csv.getAbsolutePath(),",");
        if(!csv.isFile()||csv.length()<40)throw new IOException("Native vector sample CSV is missing or empty");
        String csvHeader;
        try(BufferedReader reader=new BufferedReader(new InputStreamReader(new FileInputStream(csv),StandardCharsets.UTF_8))) {
            csvHeader=reader.readLine();String line;
            while((line=reader.readLine())!=null) {
                if(line.trim().isEmpty())continue;
                String[] cells=line.split(",",-1);if(cells.length!=7)throw new IOException("Unexpected native sample CSV row shape");
                boolean finite=true;
                for(String cell:cells) {
                    String value=cell.trim();if(value.startsWith("\"")&&value.endsWith("\"")&&value.length()>=2)value=value.substring(1,value.length()-1);
                    double number;try{number=Double.parseDouble(value);}catch(NumberFormatException ex){number=Double.NaN;}
                    finite&=Double.isFinite(number);
                }
                csvRows++;if(finite)finiteRows++;
            }
        }
        if(csvRows!=nativeRows)throw new IOException("Native sample CSV row count differs from its extracted table");
        result.put("vector_samples",map("file","vector_samples.csv","method","native_plane_probe_xyz_internal_table",
            "requested_nodes",new int[]{columns,rows},"requested_point_count",columns*rows,
            "native_subdivisions",new int[]{probe.getXResolution(),probe.getYResolution()},
            "native_table_rows",nativeRows,"finite_rows",finiteRows,"nonfinite_rows",nativeRows-finiteRows,
            "headers",headers,"csv_header",csvHeader,"column_units",units,"input_region_names",names(probe.getInputPartsCollection()),
            "probe_origin_m",probe.getOrigin(),"probe_point1_m",probe.getPoint1(),"probe_point2_m",probe.getPoint2(),
            "projected_camera_center_m",center,"camera_center_normal_offset_m",centerOffset,
            "screen_right",right,"screen_up",up,"plane_normal",normal,
            "horizontal_span_m",width,"vertical_span_m",height,"axis_aligned_bounds_m",bounds,
            "node_spacing_m",new double[]{width/(columns-1),height/(rows-1)},
            "coordinate_system",table.getCoordinateSystem().getPresentationName(),"extract_vertex_data",table.getExtractVertexData(),
            "velocity_components",definitions,"wall_distance_function",distance.getFunctionName(),
            "velocity_definition","original global Velocity X/Y/Z; no normalization or masking; independent of displayed vector_mode",
            "validity_note","Native rows may be fewer than requested fluid points. Missing samples are not filled. Reject nonfinite values and undefined zero-speed directions; complete downstream glyphs still require a fluid-domain containment check."));
        if(nativeRows==0||finiteRows==0)throw new IllegalStateException("Sampling window contains no finite native fluid velocity/WallDistance/coordinate rows");
        artifacts.add("vector_samples.csv");sim.println("STARCCM_MCP_VECTOR_SAMPLES rows="+nativeRows+" finite="+finiteRows+" file="+csv);
    }

    private void addVectors(Scene scene,Part input,FieldFunction planar,String title,int grid,double minimum,double maximum) {
        VectorDisplayer vectors=scene.getDisplayerManager().createVectorDisplayer(title);
        vectors.getInputParts().setObjects(input);vectors.getVectorDisplayQuantity().setFieldFunction(planar);
        result.put("vector_display_field_function",vectors.getVectorDisplayQuantity().getFieldFunction().getFunctionName());
        result.put("vector_display_input_part_names",names(vectors.getInputParts().getObjects()));
        if(Double.isFinite(minimum)&&Double.isFinite(maximum)) {
            VectorDisplayQuantity quantity=vectors.getVectorDisplayQuantity();quantity.setUnits(sim.getUnitsManager().getUnits("m/s"));
            // A zero display vector is a rejected near-wall/undefined seed.
            quantity.setAutoRange(false);quantity.getMinimumValue().setInternalValue(Math.max(1e-12,minimum));quantity.getMaximumValue().setInternalValue(maximum);quantity.setClip(ClipMode.BOTH);
        }
        vectors.setConstrain(VectorProjectionMode.TANGENTIAL);vectors.setVectorColorModeEnum(VectorColorMode.CONSTANT);
        vectors.setDisplayerColor(new DoubleVector(new double[]{0,0,0}));vectors.getLegend().setVisible(false);
        if(vectorSeedMargin!=null) {
            vectors.setColorMode(VectorColorMode.SCALAR);
            ColoringScalarDisplayQuantity coloring=vectors.getColoringScalar();
            coloring.setFieldFunction(vectorSeedMargin);coloring.setUnits(sim.getUnitsManager().getUnits("m"));
            coloring.setAutoRange(AutoRangeMode.NONE);
            coloring.getMinimumValue().setInternalValue(1e-12);coloring.getMaximumValue().setInternalValue(1.0);
            coloring.setClip(ClipMode.MIN);
            vectors.getLegend().setLookupTable(customColors(title+"_black_RGB",new double[]{0,0,0,0,1,0,0,0}));
            vectors.getLegend().setVisible(false);
            result.put("vector_seed_coloring_field_function",coloring.getFieldFunction().getFunctionName());
            result.put("vector_seed_coloring_clip",coloring.getClipEnum().toString());
            result.put("vector_seed_coloring_range_m",new double[]{coloring.getMinimumValue().getSIValue(),coloring.getMaximumValue().getSIValue()});
            result.put("vector_seed_coloring_units",coloring.getUnits().getPresentationName());
            result.put("vector_native_color_mode",vectors.getVectorColorModeEnum().toString());
            result.put("vector_native_coloring_quantity_class",vectors.getColoringDisplayQuantity().getClass().getName());
        }
        GlyphSettings glyph=vectors.getGlyphSettings();
        if(get("vector_sampling").equals("uniform")||get("vector_density").equals("transverse_speed")) {
            glyph.setSpacingMode(VectorSpacingMode.UNIFORM);
            int rows=Math.max(2,(int)Math.round(grid*(double)integer("height")/integer("width")));
            int[] counts=new int[]{grid,rows,1};glyph.getUniformSpacing().setNGridPoints(new IntVector(counts));
            IntVector actual=glyph.getUniformSpacing().getNGridPoints();
            result.put("vector_grid_actual",new int[]{actual.get(0),actual.get(1),actual.get(2)});
        } else {
            glyph.setSpacingMode(VectorSpacingMode.GEOMETRIC);int onRatio=Math.max(1,(int)Math.round(2000.0/grid));glyph.setOnRatio(onRatio);result.put("vector_on_ratio",onRatio);
        }
        // DIRECT multiplies the numeric vector in its explicit display units. STAR labels
        // DirectLength as length, so store metres here, never assign incompatible seconds.
        // With m/s display units, its numeric value implements the requested physical time scale.
        vectors.getVectorDisplayQuantity().setUnits(sim.getUnitsManager().getUnits("m/s"));
        if(get("vector_length_mode").equals("magnitude")) {
            glyph.setLengthMode(VectorLengthMode.MAGNITUDE);glyph.setScaleMode(VectorScaleMode.DIRECT);
            glyph.getDirectLength().setUnits(sim.getUnitsManager().getUnits("m"));
            glyph.getDirectLength().setValue(number("vector_length_scale_s"));
            result.put("native_vector_direct_length",map("SI_value",glyph.getDirectLength().getSIValue(),"units",glyph.getDirectLength().getUnits().getPresentationName(),"display_speed_units","m/s"));
        } else {
            glyph.setLengthMode(VectorLengthMode.CONSTANT);glyph.setScaleMode(VectorScaleMode.ABSOLUTE);
            glyph.getAbsoluteLength().setUnits(sim.getUnitsManager().getUnits("m"));glyph.getAbsoluteLength().setValue(number("camera_width_m")*number("vector_length_fraction"));
        }
        String style=get("vector_glyph_style");
        glyph.setVectorStyle(style.equals("wireframe_2d")?VectorStyle.WIREFRAME_2D:style.equals("head_3d_tail_2d")?VectorStyle.HEAD_3D_TAIL_2D:VectorStyle.FILLED_2D);
        glyph.setConstantTipScale(bool("vector_constant_tip_size"));
        glyph.setTipScale(number("vector_tip_scale"));vectors.setLineWidth(number("vector_line_width"));
        result.put("native_vector_length_mode",glyph.getLengthModeEnum().toString());
        result.put("native_vector_scale_mode",glyph.getScaleModeEnum().toString());
        result.put("native_vector_spacing_mode",glyph.getSpacingModeEnum().toString());
        result.put("native_vector_projection_mode",vectors.getConstrainEnum().toString());
        result.put("vector_glyph_style",style);result.put("vector_constant_tip_size",glyph.getConstantTipScale());
        result.put("vector_line_width",number("vector_line_width"));result.put("vector_tip_scale",number("vector_tip_scale"));
        result.put("vector_display_field_function",vectors.getVectorDisplayQuantity().getFieldFunction().getFunctionName());
        result.put("vector_display_input_part_names",names(vectors.getInputParts().getObjects()));
        if(vectorSeedMargin!=null) {
            ColoringScalarDisplayQuantity coloring=vectors.getColoringScalar();
            result.put("vector_seed_coloring_field_function",coloring.getFieldFunction().getFunctionName());
            result.put("vector_seed_coloring_clip",coloring.getClipEnum().toString());
            result.put("vector_seed_coloring_auto_range",coloring.getAutoRangeEnum().toString());
            result.put("vector_seed_coloring_units",coloring.getUnits().getPresentationName());
            result.put("vector_seed_coloring_color_map",colorMap(vectors.getLegend().getLookupTable()));
        }
        result.put("vector_sampling",get("vector_sampling"));
    }

    private String guardedVector(String definition,FieldFunction planar) {
        double clearance=number("vector_wall_clearance_m"),factor=number("vector_wall_clearance_factor");
        if(clearance<=0&&factor<=0)return definition;
        FieldFunction distance=sim.getFieldFunctionManager().getFunction("WallDistance");
        if(distance==null)throw new IllegalStateException("WallDistance required for native glyph clearance");
        String length=get("vector_length_mode").equals("magnitude")?
            "("+number("vector_length_scale_s")+"*mag($$"+planar.getFunctionName()+"))":String.valueOf(number("camera_width_m")*number("vector_length_fraction"));
        String threshold="max("+clearance+","+factor+"*("+length+"))";
        String condition="${"+distance.getFunctionName()+"} > "+threshold;
        result.put("vector_seed_guard_method","legacy_masked_vector");
        result.put("vector_seed_guard_definition",condition);
        result.put("vector_seed_guard_note","Native seed rejection before glyph rendering; zero rejected vectors are clipped. Length-dependent clearance uses the local projected speed, never the global maximum.");
        return "(("+condition+") ? 1.0 : 0.0)*("+definition+")";
    }

    private UserFieldFunction scalarSeedMargin(PlaneSection plane,FieldFunction planar,String stamp) {
        FieldFunction distance=sim.getFieldFunctionManager().getFunction("WallDistance");
        if(distance==null)throw new IllegalStateException("WallDistance required for native glyph clearance");
        String glyphLength=get("vector_length_mode").equals("magnitude")?
            number("vector_length_scale_s")+"*mag($$"+planar.getFunctionName()+")":
            String.valueOf(number("camera_width_m")*number("vector_length_fraction"));
        String definition="${"+distance.getFunctionName()+"}-max("+number("vector_wall_clearance_m")+","+
            number("vector_wall_clearance_factor")+"*("+glyphLength+"))-"+number("vector_wall_padding_m");
        UserFieldFunction margin=field(stamp+"_seed_margin",definition,false);
        margin.setDimensions(Dimensions.Builder().length(1).build());
        result.put("vector_seed_guard_method","native_coloring_scalar_clip");
        result.put("vector_seed_margin_definition",margin.getDefinition());result.put("vector_seed_margin_field_function",margin.getFunctionName());
        result.put("vector_seed_margin_dimensions",margin.getDimensions().toString());result.put("vector_seed_margin_units","m");
        result.put("vector_seed_margin_statistics",range(margin,plane));
        result.put("vector_seed_scalar_source_part_names",Arrays.asList(plane.getPresentationName()));
        result.put("vector_seed_guard_note",(get("vector_length_mode").equals("magnitude")?
            "The original planar vector controls direction and magnitude. ":
            "The original planar vector controls direction; glyph length is a fixed physical value. ")+
            "An independent continuous length-margin coloring scalar with MIN clipping filters native uniform glyphs; the lookup table is uniformly black.");
        return margin;
    }

    private Scene createScalarScene(String title) {
        Set<SceneBase> old=new HashSet<SceneBase>(sim.getSceneManager().getObjects());
        sim.getSceneManager().createScalarSceneAndWait(title,"Outline","Scalar");
        for(SceneBase s:sim.getSceneManager().getObjects())if(!old.contains(s)&&s instanceof Scene){Scene scene=(Scene)s;scene.initializeAndWait();scene.open(true);return scene;}
        throw new IllegalStateException("Created native scene missing");
    }
    private Map<String,Object> colorMap(LookupTable table) {
        ColorMap colors=table.getColorMap();
        return map("name",table.getPresentationName(),"color_space_id",colors.getColorSpace(),
                   "color_values",colors.getColorValues(),"alpha_values",colors.getAlphaValues(),
                   "native_color_space_constants",map("RGB",LookupTable.RGB,"HSV",LookupTable.HSV,"LAB",LookupTable.LAB,"DIV",LookupTable.DIV,"HSVW",LookupTable.HSVW));
    }
    private LookupTable customColors(String name,double[] points) {
        UserLookupTable table=sim.get(LookupTableManager.class).createLookupTable();table.setPresentationName(name);
        table.setColorMap(new ColorMap(new DoubleVector(points),new DoubleVector(new double[]{0,1,1,1}),LookupTable.RGB));
        return table;
    }
    private void setCamera(Scene scene) {
        double[] center=vector("camera_center_m"),normal=vector("normal"),up=vector("camera_up");
        double distance=Math.max(1.0,number("camera_width_m")*10.0);double[] position=new double[3];
        for(int i=0;i<3;i++)position[i]=center[i]+normal[i]*distance;
        CurrentView view=scene.getCurrentView();view.setProjectionModeToParallel();
        view.setFocalPoint(new DoubleVector(center));view.setPosition(new DoubleVector(position));view.setViewUp(new DoubleVector(up));
        // Native parallel scale is vertical half-height; width is a true horizontal SI span.
        view.setParallelScale(number("camera_width_m")*integer("height")/(2.0*integer("width")));
    }
    private void export(Scene scene,ScalarDisplayer scalar,FieldFunction field,double[] range,String filename) throws Exception {
        ScalarDisplayQuantity q=scalar.getScalarDisplayQuantity();q.setFieldFunction(field);q.setAutoRange(false);q.setRangeMin(range[0]);q.setRangeMax(range[1]);
        q.setUnits(sim.getUnitsManager().getUnits("m/s"));
        // Changing a field can restore its default LUT; choose the LUT afterwards.
        scalar.getLegend().setLookupTable(filename.startsWith("primary")?primaryColors:secondaryColors);
        scalar.getLegend().setLevels(256);
        if(bool("export_legend_images")&&!filename.equals("vectors.png")) {
            scalar.getLegend().setVisible(true);scene.refreshSceneAndWait();
            String legendName=filename.replace(".png","_with_legend.png");
            scene.printAndWait(new File(output,legendName).getAbsolutePath(),1,integer("width"),integer("height"));artifacts.add(legendName);
        }
        scalar.getLegend().setVisible(bool("show_legend"));
        scene.refreshSceneAndWait();scene.printAndWait(new File(output,filename).getAbsolutePath(),1,integer("width"),integer("height"));
        if(!new File(output,filename).isFile()||new File(output,filename).length()<100)throw new IOException("Native PNG export missing: "+filename);
        artifacts.add(filename);sim.println("STARCCM_MCP_PNG "+filename);
    }
    private UserFieldFunction field(String name,String definition,boolean vector) {
        UserFieldFunction f=sim.getFieldFunctionManager().createFieldFunction();f.setPresentationName(name);f.setFunctionName(name);
        f.getTypeOption().setSelected(vector?FieldFunctionTypeOption.Type.VECTOR:FieldFunctionTypeOption.Type.SCALAR);
        f.setDimensions(Dimensions.Builder().length(1).time(-1).build());f.setDefinition(definition);return f;
    }
    private Map<String,Object> range(FieldFunction field,PlaneSection plane) {
        MinReport min=sim.getReportManager().createReport(MinReport.class);min.setFieldFunction(field);min.getParts().setObjects(plane);
        MaxReport max=sim.getReportManager().createReport(MaxReport.class);max.setFieldFunction(field);max.getParts().setObjects(plane);
        double a=min.monitoredValue(),b=max.monitoredValue();
        if(!Double.isFinite(a)||!Double.isFinite(b)||!min.getMonitoredErrorLog().trim().isEmpty()||!max.getMonitoredErrorLog().trim().isEmpty())throw new IllegalStateException("Section field evaluation failed or empty section");
        return map("minimum_SI",a,"maximum_SI",b);
    }
    private static String dotVelocity(double[] direction) {
        return "("+direction[0]+"*$$Velocity[0]+"+direction[1]+"*$$Velocity[1]+"+direction[2]+"*$$Velocity[2])";
    }
    private static String vectorExpression(double[] flow,double[] normal,String mode) {
        String dot=dotVelocity(flow);String[] components=new String[3];
        for(int i=0;i<3;i++)components[i]="($$Velocity["+i+"]"+(mode.equals("transverse")?"-"+flow[i]+"*("+dot+")":"")+")";
        String projectedDot="("+normal[0]+"*"+components[0]+"+"+normal[1]+"*"+components[1]+"+"+normal[2]+"*"+components[2]+")";
        return "["+components[0]+"-"+normal[0]+"*"+projectedDot+","+components[1]+"-"+normal[1]+"*"+projectedDot+","+components[2]+"-"+normal[2]+"*"+projectedDot+"]";
    }

    private NamedObject resolve(String exact) {
        List<NamedObject> found=new ArrayList<NamedObject>();
        for(Region r:sim.getRegionManager().getObjects()) {
            if(name(r).equals(exact)||("region:"+name(r)).equals(exact))found.add(r);
            for(Boundary b:r.getBoundaryManager().getObjects())if((name(r)+"/"+name(b)).equals(exact))found.add(b);
        }
        for(Part p:sim.getPartManager().getObjects())if(name(p).equals(exact)||("part:"+name(p)).equals(exact))found.add(p);
        for(GeometryPart p:sim.get(SimulationPartManager.class).getParts())if(name(p).equals(exact)||("geometry:"+name(p)).equals(exact))found.add(p);
        if(found.size()!=1)throw new IllegalArgumentException("Input name must identify exactly one object: "+exact+" (matches="+found.size()+")");
        return found.get(0);
    }
    private Report exactReport(String exact) {for(Report r:sim.getReportManager().getObjects())if(name(r).equals(exact))return r;throw new IllegalArgumentException("Report missing: "+exact);}
    private Part exactPart(String exact) {for(Part p:sim.getPartManager().getObjects())if(name(p).equals(exact))return p;throw new IllegalArgumentException("Part missing: "+exact);}
    private MeshOperation exactMesh(String exact) {for(MeshOperation m:sim.get(MeshOperationManager.class).getObjects())if(name(m).equals(exact))return m;throw new IllegalArgumentException("Mesh operation missing: "+exact);}
    private List<String> list(String key) {List<String> values=new ArrayList<String>();for(int i=0;i<integer(key+".count");i++)values.add(get(key+"."+i));return values;}
    private String get(String key) {String s=request.getProperty(key);if(s==null)throw new IllegalArgumentException("Missing request value: "+key);return s;}
    private int integer(String key) {return Integer.parseInt(get(key));}
    private double number(String key) {return Double.parseDouble(get(key));}
    private boolean bool(String key) {return Boolean.parseBoolean(get(key));}
    private double[] vector(String key) {String[] v=get(key).split(",");double[] out=new double[v.length];for(int i=0;i<v.length;i++)out[i]=Double.parseDouble(v[i]);return out;}
    private static String requiredEnv(String name) {String value=System.getenv(name);if(value==null||value.trim().isEmpty())throw new IllegalArgumentException("Missing environment: "+name);return value;}
    private static String name(Object object) {return object instanceof NamedObject?((NamedObject)object).getPresentationName():String.valueOf(object);}
    private static List<String> names(Collection<?> objects) {List<String> out=new ArrayList<String>();for(Object o:objects)out.add(name(o));return out;}
    private static Map<String,Object> map(Object... items) {Map<String,Object> out=new LinkedHashMap<String,Object>();for(int i=0;i+1<items.length;i+=2)out.put(String.valueOf(items[i]),items[i+1]);return out;}
    private static PrintWriter writer(File file) throws IOException {return new PrintWriter(new OutputStreamWriter(new FileOutputStream(file),StandardCharsets.UTF_8));}
    private static void writeJson(File file,Object data) throws IOException {try(PrintWriter w=writer(file)){w.println(json(data));}}
    private static String csv(Object object) {return object==null?"":"\""+String.valueOf(object).replace("\"","\"\"")+"\"";}
    private static String json(Object value) {
        if(value==null)return "null";
        if(value instanceof Number){double n=((Number)value).doubleValue();return Double.isFinite(n)?value.toString():"null";}
        if(value instanceof Boolean)return value.toString();
        if(value instanceof Map<?,?>){StringBuilder s=new StringBuilder("{");for(Map.Entry<?,?> e:((Map<?,?>)value).entrySet()){if(s.length()>1)s.append(',');s.append(json(String.valueOf(e.getKey()))).append(':').append(json(e.getValue()));}return s.append('}').toString();}
        if(value instanceof Collection<?>){StringBuilder s=new StringBuilder("[");for(Object v:(Collection<?>)value){if(s.length()>1)s.append(',');s.append(json(v));}return s.append(']').toString();}
        if(value.getClass().isArray()){StringBuilder s=new StringBuilder("[");for(int i=0;i<java.lang.reflect.Array.getLength(value);i++){if(i>0)s.append(',');s.append(json(java.lang.reflect.Array.get(value,i)));}return s.append(']').toString();}
        if(value instanceof DoubleVector) {DoubleVector vector=(DoubleVector)value;StringBuilder s=new StringBuilder("[");for(int i=0;i<vector.size();i++){if(i>0)s.append(',');s.append(vector.get(i));}return s.append(']').toString();}
        StringBuilder s=new StringBuilder("\"");String text=String.valueOf(value);for(int i=0;i<text.length();i++){char c=text.charAt(i);switch(c){case '\\':s.append("\\\\");break;case '"':s.append("\\\"");break;case '\n':s.append("\\n");break;case '\r':s.append("\\r");break;case '\t':s.append("\\t");break;default:if(c<32)s.append(String.format("\\u%04x",(int)c));else s.append(c);}}return s.append('"').toString();
    }
}
