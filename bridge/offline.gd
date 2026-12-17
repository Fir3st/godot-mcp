extends SceneTree

const Graph = preload("graph.gd")
const Values = preload("native.gd")
const Reflection = preload("reflection.gd")
const Events = preload("events.gd")
var v = Values.new()

func _initialize():
	_run.call_deferred()

func _run():
	var path = OS.get_cmdline_user_args()[0]
	var job = JSON.parse_string(FileAccess.get_file_as_string(path))
	var a = job.args
	var result
	v.context(self,current_scene)
	v.typed_output = a.get("typed",false)
	match job.op:
		"scene_edit", "scene_tree": result = _scene(a, job.get("output",""))
		"resource": result = _resource(a, job.get("output",""))
		"project_settings": result = _settings(a, job.get("output",""))
		"launch_info": result = _launch_info(a.target)
		"api": result = Reflection.describe(a,v)
		"api_audit": result = Reflection.audit(a.manifest)
		"asset_info": result = _asset(a)
		"script_task": result = await v.run_task(a,self,current_scene,null)
		"native_batch":
			v.diagnostic = Events.new()
			OS.add_logger(v.diagnostic)
			if not a.has("path"):
				result = v.batch(null,a.ops)
			elif a.path.ends_with(".tscn"):
				result = _scene(a, job.get("output",""), true)
			else:
				result = _resource(a, job.get("output",""), true)
			OS.remove_logger(v.diagnostic)
		"editor_install":
			var plugins = Array(ProjectSettings.get_setting("editor_plugins/enabled",PackedStringArray()))
			plugins.erase(a.plugin)
			if a.enabled:
				plugins.append(a.plugin)
			ProjectSettings.set_setting("editor_plugins/enabled",PackedStringArray(plugins))
			result = _settings({},job.output)
		_: v.fail("Unsupported offline operation")
	if v.problem.is_empty() and job.has("output") and a.has("path") and FileAccess.file_exists(a.path):
		var uid = _uid(a.path)
		if uid != ResourceUID.INVALID_ID and ResourceSaver.set_uid(job.output,uid) != OK:
			v.fail("Could not preserve resource UID")
	if not v.problem.is_empty():
		result = {"error":v.problem}
	if job.op == "native_batch":
		result.timings = v.timings
	var file = FileAccess.open(path + ".out",FileAccess.WRITE)
	file.store_string(JSON.stringify(result, "", false, true))
	file.close()
	quit()

func _launch_info(target):
	var size := Vector2i(1440,900)
	if target != "editor":
		var setting := "display/window/size/"
		size = Vector2i(ProjectSettings.get_setting_with_override(setting+"window_width_override"),
			ProjectSettings.get_setting_with_override(setting+"window_height_override"))
		if size.x <= 0 or size.y <= 0:
			size = Vector2i(ProjectSettings.get_setting_with_override(setting+"viewport_width"),
				ProjectSettings.get_setting_with_override(setting+"viewport_height"))
	# Godot's macOS embedded display consumes a framed debugger Variant.
	# OpenGL needs the host resize even when --resolution was supplied.
	# The macOS host sends physical pixels on a virtual 2x display.
	var source_size := size
	if target != "editor" and not ProjectSettings.get_setting_with_override("display/window/dpi/allow_hidpi"):
		source_size *= 2
	var body := var_to_bytes(["embed:window_size",1,[source_size]])
	var packet := PackedByteArray()
	packet.resize(4)
	packet.encode_u32(0,body.size())
	packet.append_array(body)
	return {"scene":ProjectSettings.get_setting_with_override("application/run/main_scene"),
		"resolution":"%dx%d" % [size.x,size.y],"packet":Array(packet),
		"fps":ProjectSettings.get_setting_with_override("application/run/max_fps")}

func _scene(a, output, native = false):
	var scene: Node
	var graph = Graph.new(v,null)
	if a.has("root_class"):
		scene = graph.make_node(a.root_class, a.get("root_name","Root"))
	else:
		scene = graph.instance(a.path)
	if scene == null:
		return {}
	graph.root = scene
	var index := 0
	var result = {}
	if native:
		result = v.batch(scene,a.ops)
	for op in [] if native else a.get("ops", []):
		graph.apply(op)
		if not v.problem.is_empty():
			v.problem = "Operation %d: %s" % [index, v.problem]
			break
		index += 1
	if v.problem.is_empty():
		if output.is_empty() and not native:
			result = v.describe(scene, a)
		elif not output.is_empty():
			var packed = PackedScene.new()
			if packed.pack(scene) != OK or ResourceSaver.save(packed, output) != OK:
				v.fail("Failed to pack or save scene")
			if not native:
				result = {"root":scene.name,"operations":index}
	scene.free()
	return result

func _resource(a, output, native = false):
	var asset
	if a.has("class"):
		asset = v.decode({"$new":a["class"]})
	else:
		asset = ResourceLoader.load(a.path)
	if not asset is Resource:
		return v.fail("Cannot load resource")
	var result = {}
	if native:
		result = v.batch(asset,a.ops)
	if not output.is_empty():
		v.assign(asset,a.get("props",{}))
		if v.problem.is_empty() and ResourceSaver.save(asset,output) != OK:
			v.fail("Resource save failed")
	if native:
		return result
	return {"class":asset.get_class(),"props":v.inspect(asset,a.get("properties",[]))}

func _settings(a, output):
	var settings = {}
	for key in a.get("keys",[]):
		settings[key] = v.encode(ProjectSettings.get_setting(key))
	for key in a.get("changes",{}):
		var value = v.decode(a.changes[key])
		if value is float and value == floor(value) and ProjectSettings.get_setting(key) is int:
			value = int(value)
		ProjectSettings.set_setting(key,value)
		settings[key] = v.encode(ProjectSettings.get_setting(key))
	if not output.is_empty() and v.problem.is_empty() and ProjectSettings.save_custom(output) != OK:
		v.fail("Could not save project settings")
	return {"settings":settings}

func _uid(path):
	var id = ResourceLoader.get_resource_uid(path)
	# An unindexed text resource can already carry a UID in its first line.
	if id == ResourceUID.INVALID_ID and path.get_extension() in ["tscn","tres"]:
		var file = FileAccess.open(path,FileAccess.READ)
		if file:
			var header = file.get_line()
			var marker = ' uid="'
			var pos = header.find(marker)
			if pos >= 0:
				var uid = header.substr(pos + marker.length()).get_slice('"',0)
				id = ResourceUID.text_to_id(uid)
				if id == ResourceUID.INVALID_ID:
					v.fail("Invalid resource UID")
	return id

func _asset(a):
	var uid = _uid(a.path)
	return {"uid":ResourceUID.id_to_text(uid) if uid != -1 else null,
		"dependencies":Array(ResourceLoader.get_dependencies(a.path)), "exists":ResourceLoader.exists(a.path)}
