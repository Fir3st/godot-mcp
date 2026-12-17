@tool
extends Node

const Graph = preload("graph.gd")
const Values = preload("native.gd")
const Reflection = preload("reflection.gd")
const Handles = preload("handles.gd")
var _handles
const Events = preload("events.gd")
const DIR = "res://.godot/gdmcp/"
var _tree: SceneTree
var _editor
var _prefix: String
var _session: String
var _logger
var _busy := false
var _next_check := 0
var _pace_frames := false
var _next_frame_us := 0
var _v
var _stopping := false
var _restarting := false
var launching_play := false

func start(tree, editor):
	_tree = tree
	_editor = editor
	name = "GodotMCPBridge"
	process_mode = Node.PROCESS_MODE_ALWAYS
	_prefix = DIR + ("editor" if editor else "game")
	_session = str(OS.get_process_id()) + "-" + str(Time.get_unix_time_from_system())

func _ready():
	if not DirAccess.dir_exists_absolute(DIR):
		set_process(false)
		return
	_handles = Handles.new(_session)
	var display := DisplayServer.get_name()
	_pace_frames = display == "embedded" or (_editor != null and display == "headless")
	_logger = Events.new()
	OS.add_logger(_logger)
	var info = {"pid":OS.get_process_id(),"session":_session,
		"display":display,"version":Engine.get_version_info().string,"protocol":2,
		"background_play":_editor != null}
	_write(_prefix + ".info", info)

func _exit_tree():
	if _logger:
		_handles.close()
		OS.remove_logger(_logger)
		var filename = _prefix + ".info"
		if FileAccess.file_exists(filename):
			var info = JSON.parse_string(FileAccess.get_file_as_string(filename))
			if info is Dictionary and info.get("session") == _session:
				DirAccess.remove_absolute(filename)

func _write(path, data):
	var tmp = path + ".tmp"
	var stream = FileAccess.open(tmp,FileAccess.WRITE)
	if stream == null:
		return
	stream.store_string(JSON.stringify(data,"",false,true))
	stream.close()
	DirAccess.rename_absolute(tmp,path)

func _pace_background():
	# Godot 4.8 can spin through thousands of idle frames without a macOS window.
	# Use absolute deadlines so timer jitter doesn't accumulate during play.
	var fps := 30 if _editor else Engine.max_fps
	if fps <= 0:
		return
	var now := Time.get_ticks_usec()
	if _next_frame_us > now:
		OS.delay_usec(_next_frame_us - now)
	_next_frame_us = maxi(_next_frame_us,now) + int(1000000.0 / fps)

func _process(_delta):
	if _pace_frames:
		_pace_background()
	if _busy or Time.get_ticks_msec() < _next_check:
		return
	_next_check = Time.get_ticks_msec() + 25
	var path = _prefix + ".request"
	if not FileAccess.file_exists(path):
		return
	var job = JSON.parse_string(FileAccess.get_file_as_string(path))
	if not job is Dictionary or job.get("session") != _session:
		return
	if DirAccess.rename_absolute(path,_prefix+".busy") != OK:
		return
	_busy = true
	_v = Values.new()
	_v.registry = _handles
	_v.diagnostic = _logger
	_v.client_id = job.get("client","")
	_v.typed_output = job.args.get("typed",false)
	var events = _logger.take(job.id)
	var response
	if Time.get_unix_time_from_system() > job.deadline:
		_v.fail("Request expired before dispatch")
	else:
		response = await _dispatch(job.op, job.args)
	var recent = _logger.take("")
	for event in recent:
		if event.level == "error":
			_v.fail(event.message)
	events.append_array(recent)
	DirAccess.remove_absolute(_prefix+".busy")
	_write(_prefix+".reply",{"id":job.id,"result":response,"error":_v.problem,
		"events":events,"timings":_v.timings})
	_v = null
	_busy = false
	if _stopping:
		_tree.quit()
	elif _restarting:
		_editor.restart_editor(true)

func _dispatch(op, a):
	var scene = _editor.get_edited_scene_root() if _editor else _tree.current_scene
	_v.context(_tree,scene,_editor,get_parent() if _editor else null)
	match op:
		"api": return Reflection.describe(a,_v)
		"api_audit": return Reflection.audit(a.manifest)
		"native_handles": return _handles.manage(_v.client_id,a,_v)
		"status":
			var result = {"session":_session, "display":DisplayServer.get_name(),
				"frame":Engine.get_process_frames(), "paused":_tree.paused,
				"scene":scene.scene_file_path if scene else null, "time_scale":Engine.time_scale}
			if _editor:
				result.open = _editor.get_open_scenes()
				result.unsaved = _editor.get_unsaved_scenes()
				result.playing = _editor.is_playing_scene()
				result.scanning = _editor.get_resource_filesystem().is_scanning()
				result.selection = _editor.get_selection().get_selected_nodes().map(func(n): return str(n.get_path()))
			return result
		"tree": return _v.describe(scene,a)
		"native_batch":
			# EditorInterface.play_* is also available through native calls.
			launching_play = true
			var result = _v.batch(scene,a.ops)
			launching_play = false
			if _editor and is_instance_valid(scene) and _v.edited and scene == _editor.get_edited_scene_root():
				_editor.mark_scene_as_unsaved()
			return result
		"script_task": return await _v.run_task(a,_tree,scene,_editor)
		"capture": return await _capture(a)
		"stop":
			if _editor and (not _editor.get_unsaved_scenes().is_empty() or _editor.is_playing_scene()):
				return _v.fail("Save scenes and stop play mode first")
			_stopping = true
			return {"stopping":true}
		"edit":
			Graph.new(_v,scene,_editor).apply(a.operation)
			return {"applied":a.operation.op}
		"set":
			var obj = _v.find(scene,a.node)
			if not obj:
				return {}
			Graph.new(_v,scene,_editor).apply({"op":"set","node":a.node,"props":a.props})
			return {"props":_v.inspect(obj,a.props.keys())} if _v.problem.is_empty() else {}
		"editor":
			if _editor:
				return await _editor_action(a,scene)
	if _editor:
		return _v.fail("Operation requires game")
	match op:
		"control":
			match a.action:
				"pause": _tree.paused = true
				"resume": _tree.paused = false
				"speed": Engine.time_scale = a.speed
				"step", "wait":
					if a.action == "step":
						# Start at the boundary before node processing, even when
						# this bridge runs after the scene's final process callback.
						_tree.paused = true
						await _tree.process_frame
						_tree.paused = false
					for i in int(a.get("frames",1)):
						await _tree.process_frame
					if a.action == "step":
						_tree.paused = true
				"change", "reload":
					var err = _tree.reload_current_scene() if a.action == "reload" else _tree.change_scene_to_file(a.path)
					if err != OK:
						return _v.fail(error_string(err))
					await _tree.scene_changed
			return await _dispatch("status",{})
		"input":
			for item in a.events:
				if item.has("event"):
					var event = _v.decode(item.event)
					if not event is InputEvent:
						return _v.fail("Expected InputEvent")
					Input.parse_input_event(event)
				elif item.has("action"):
					if not InputMap.has_action(item.action):
						return _v.fail("Unknown input action " + item.action)
					var event = InputEventAction.new()
					event.action = item.action
					event.pressed = item.pressed
					event.strength = item.get("strength",1.0)
					Input.parse_input_event(event)
				Input.flush_buffered_events()
				for frame in int(item.get("frames",1)):
					await _tree.process_frame
			return {"count":a.events.size(),"frame":Engine.get_process_frames()}
		"call":
			var target = _v.find(scene,a.node)
			if target == null or not target.has_method(a.method):
				return _v.fail("Method not found")
			if ClassDB.class_has_method(target.get_class(),a.method):
				return {"value":_v.encode(_v.native_method(target,a.method,a.get("args",[])))}
			if not a.has("missing_api"):
				return _v.fail("Project method requires missing_api. Prefer a native method.")
			var args = _v.decode(a.get("args",[]))
			if _v.problem.is_empty():
				var value = await target.callv(a.method,args)
				return {"value":_v.encode(value)}
		"profile":
			var samples = []
			var monitor_names = ClassDB.class_get_enum_constants("Performance","Monitor")
			for i in int(a.get("samples",1)):
				if i > 0:
					for j in int(a.get("interval",1)):
						await _tree.process_frame
				var sample = {"frame":Engine.get_process_frames(),"ticks_us":Time.get_ticks_usec()}
				for monitor in Performance.MONITOR_MAX:
					var key = monitor_names[monitor]
					sample[key] = Performance.get_monitor(monitor)
				for watch in a.get("watch",[]):
					var obj = _v.find(_tree.current_scene,watch.node)
					if not obj:
						return {}
					sample[watch.node] = _v.inspect(obj,watch.properties)
				samples.append(sample)
			return {"samples":samples}
	return _v.fail("Unknown bridge command")

func _editor_action(a, scene):
	match a.action:
		"restart":
			if not _editor.get_unsaved_scenes().is_empty() or _editor.is_playing_scene():
				return _v.fail("Save scenes and stop play mode first")
			_restarting = true
			return {"restarting":true}
		"open": _editor.open_scene_from_path(a.path)
		"reload":
			if a.path in _editor.get_unsaved_scenes():
				return _v.fail("Scene has unsaved changes")
			_editor.reload_scene_from_path(a.path)
		"save":
			if not scene or scene.scene_file_path.is_empty():
				return _v.fail("Expected an open scene with a file path")
			if DisplayServer.get_name() == "headless":
				# The dummy renderer has no texture for Godot's scene thumbnail.
				_editor.save_scene_as(scene.scene_file_path, false)
			else:
				var err = _editor.save_scene()
				if err != OK:
					return _v.fail(error_string(err))
		"save_all": _editor.save_all_scenes()
		"select":
			var obj = _v.find(scene,a.node)
			if not obj:
				return {}
			var selection = _editor.get_selection()
			selection.clear()
			selection.add_node(obj)
			_editor.edit_node(obj)
		"script":
			var script = ResourceLoader.load(a.path)
			if not script is Script:
				return _v.fail("Expected script")
			_editor.edit_script(script, int(a.get("line",1))-1)
		"screen": _editor.set_main_screen_editor(a.screen)
		"scan": _editor.get_resource_filesystem().scan()
		"reimport": _editor.get_resource_filesystem().reimport_files(PackedStringArray(a.paths))
		"play", "play_current":
			launching_play = true
			if a.action == "play_current":
				_editor.play_current_scene()
			elif a.has("path"):
				_editor.play_custom_scene(a.path)
			else:
				_editor.play_main_scene()
			launching_play = false
		"stop_play": _editor.stop_playing_scene()
		"undo", "redo":
			if not scene:
				return _v.fail("No edited scene")
			var manager = _editor.get_editor_undo_redo()
			var history = manager.get_history_undo_redo(manager.get_object_history_id(scene))
			if history == null or not (history.undo() if a.action == "undo" else history.redo()):
				return _v.fail("No action available")
		_: return _v.fail("Unknown editor action")
	await _tree.process_frame
	await _tree.process_frame
	return await _dispatch("status",{})

func _capture(a):
	if DisplayServer.get_name() == "headless":
		return _v.fail("Headless has no renderer. Use display=background on macOS or explicit display=windowed")
	var viewport = _tree.root
	if _editor:
		match a.get("view","window"):
			"2d": viewport = _editor.get_editor_viewport_2d()
			"3d": viewport = _editor.get_editor_viewport_3d(int(a.get("index",0)))
	if _editor or OS.low_processor_usage_mode:
		# An idle editor can skip drawing indefinitely.
		RenderingServer.force_draw(false)
	else:
		await RenderingServer.frame_post_draw
	var image = viewport.get_texture().get_image()
	if image == null or image.is_empty():
		return _v.fail("No rendered frame available")
	var width = int(a.get("width",1280))
	if image.get_width() > width:
		image.resize(width,maxi(1,roundi(image.get_height()*float(width)/image.get_width())),Image.INTERPOLATE_LANCZOS)
	return {"png":Marshalls.raw_to_base64(image.save_png_to_buffer()),"width":image.get_width(),"height":image.get_height()}
