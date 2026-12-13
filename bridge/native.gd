@tool
extends "values.gd"

const Handles = preload("handles.gd")

var _owned := []
var _signatures := {}
var _editor
var _root
var diagnostic
var timings := []

func context(tree, scene, editor = null, plugin = null):
	_root = scene
	_editor = editor
	_refs = {"root":scene,"tree":tree,"window":tree.root}
	if editor:
		_refs.editor = editor
		_refs.plugin = plugin

func _target(name):
	if _refs.has(name):
		return _refs[name]
	if registry:
		return registry.lookup(client_id,name,self)
	return fail("Unknown alias: " + name)

func _create(kind, props):
	if not ClassDB.class_exists(kind) or not ClassDB.can_instantiate(kind):
		return fail("Class is missing or abstract: " + kind)
	if Engine.has_singleton(kind):
		return fail("Use service to access a singleton")
	if Reflection.needs_editor(kind):
		return fail("Class requires editor target")
	var obj = ClassDB.instantiate(kind)
	if obj == null:
		return fail("Instantiation failed: " + kind)
	if not obj is RefCounted:
		_owned.append(obj)
	assign(obj,props)
	return obj

func _release_detached():
	for obj in _owned:
		if not is_instance_valid(obj):
			continue
		if registry and registry.holds(obj):
			registry.adopt(obj)
		else:
			Handles.dispose(obj)
	_owned.clear()

func batch(base, ops):
	_refs.root = base
	_root = base
	var results = []
	var handles = {}
	var issued = []
	for op in ops:
		var start = Time.get_ticks_usec()
		var result = _operation(op)
		timings.append(Time.get_ticks_usec() - start)
		if op.op == "watch" and result is String:
			issued.append(result)
		if diagnostic and problem.is_empty():
			problem = diagnostic.first_error()
		if problem.is_empty() and op.has("as"):
			_refs[op["as"]] = result
		if problem.is_empty() and op.get("keep",false):
			if registry:
				var id = registry.retain(client_id,result,self)
				if id != null:
					handles[str(results.size())] = id
					issued.append(id)
			else:
				fail("keep requires a live target")
		if not problem.is_empty():
			problem = "Operation %d: %s" % [results.size(),problem]
			if not issued.is_empty():
				registry.manage(client_id,{"action":"release","handles":issued},self)
			break
		results.append(encode(result) if op.get("return_value",true) else null)
	_release_detached()
	_refs.clear()
	return {"results":results,"handles":handles}

func _operation(op):
	var args = op.get("args",[])
	match op.op:
		"service":
			if op.service == "EditorInterface":
				return _editor if _editor else fail("EditorInterface requires editor target")
			if not Engine.has_singleton(op.service):
				return fail("Service is not available in this context: " + op.service)
			return Engine.get_singleton(op.service)
		"new": return _create(op["class"], op.get("props",{}))
		"load": return decode({"$load":op.path})
		"value": return decode(op.value)
		"static": return _static(op["class"], op.method, args)
		"construct":
			if op["class"] in ["Callable","Signal"] and args.size() == 2:
				return decode({"$type":op["class"],"args":args})
			return _expression(op["class"],args)
		"utility": return _expression(op.method,args)
		"operator": return _operator(op.method,args)
		"constant":
			if op.has("_literal"):
				var value = str_to_var(op._literal)
				if value == null:
					return fail("Cannot decode exported constant")
				return value
			if not ClassDB.class_has_integer_constant(op["class"],op.name):
				return fail("Unknown integer constant")
			return ClassDB.class_get_integer_constant(op["class"],op.name)
	var obj = _target(op.get("on","root"))
	if not problem.is_empty():
		return
	if typeof(obj) == TYPE_OBJECT and not is_instance_valid(obj):
		return fail("Object no longer exists")
	match op.op:
		"ref": return obj
		"node":
			if not obj is Node:
				return fail("Expected a Node")
			return find(obj,op.node)
		"get","index":
			var key = op.property if op.op == "get" else decode(op.key)
			if not problem.is_empty():
				return
			return _read(obj,key)
		"put":
			var key = decode(op.key)
			var value = decode(op.value)
			if not problem.is_empty():
				return
			if obj is Dictionary:
				obj[key] = value
			elif obj is Array or STRIDES.has(type_string(typeof(obj))):
				if typeof(key) != TYPE_INT or key < -obj.size() or key >= obj.size():
					return fail("Array index out of bounds")
				obj[key] = value
			else:
				return fail("put expects a collection")
			return obj
		"set":
			if not obj is Object:
				return fail("Use put for collections")
			for key in op.props:
				if not _property_access(obj,key):
					return
			assign(obj,op.props)
			_mark_edited(obj)
			return obj
		"call":
			if obj is Object:
				return native_method(obj,op.method,args)
			return _builtin(obj,op.method,args)
		"watch":
			if not registry or not obj is Object:
				return fail("Watch needs a live object")
			return registry.watch(client_id,obj,op.signal,self)
		"members":
			if not obj is Object:
				return fail("members requires an Object")
			var list
			match op.get("section","properties"):
				"signals": list = obj.get_signal_list()
				"methods": list = obj.get_method_list()
				_: list = obj.get_property_list()
			var needle = op.get("filter","").to_lower()
			var items = list.filter(func(entry):return needle.is_empty() or needle in str(entry.name).to_lower())
			var offset = int(op.get("offset",0))
			var end = offset + int(op.get("limit",50))
			return {"items":items.slice(offset,end),"total":items.size(),"next":end if end<items.size() else null}
	return fail("Unknown native operation")

func _property_access(obj, key):
	if not key is String and not key is StringName:
		fail("Expected a property name")
		return false
	if obj is Script and key == "source_code":
		fail("Use revision-checked script file tools")
		return false
	if obj.get_class() in ["ProjectSettings","EditorSettings"] and _sensitive(str(key)):
		fail("Sensitive setting is not available")
		return false
	return true

func _read(obj,key):
	if obj is Object:
		if not _property_access(obj,key):
			return
		if not key in obj:
			return fail("Unknown property " + str(key))
		return obj.get(key)
	if obj is Dictionary:
		if obj.has(key):
			return obj[key]
		return fail("Key not found")
	if obj is Array or obj is String or STRIDES.has(type_string(typeof(obj))):
		var length = obj.length() if obj is String else obj.size()
		if typeof(key) != TYPE_INT or key < -length or key >= length:
			return fail("Index out of bounds")
		return obj[key]
	if key is String and WIDTHS.has(type_string(typeof(obj))):
		return obj[key]
	return fail("Unsupported member access")

func _mark_edited(obj):
	if _editor and _root and is_instance_valid(_root):
		if obj is Node and (obj == _root or _root.is_ancestor_of(obj)):
			edited = true
		elif obj is Resource:
			edited = true

func _sensitive(name):
	for fragment in ["secret","credential","token","key_store","keystore","password","api_key","private","certificate"]:
		if fragment in name.to_lower():
			return true
	return false

func _arguments(entry, raw):
	var required = entry.args.size() - entry.default_args.size()
	if raw.size() < required or (raw.size() > entry.args.size() and not entry.flags & METHOD_FLAG_VARARG):
		return fail("Wrong number of arguments for " + str(entry.name))
	var args = decode(raw)
	if not problem.is_empty():
		return
	for i in mini(args.size(),entry.args.size()):
		var arg = entry.args[i]
		var value = args[i]
		if arg.type == TYPE_NIL:
			continue
		if arg.type == TYPE_OBJECT:
			if value == null:
				continue
			if not value is Object or not is_instance_valid(value):
				return fail("Expected object argument " + str(arg.name))
			if arg.class_name != &"" and ClassDB.class_exists(arg.class_name) and not value.is_class(arg.class_name):
				return fail("Expected " + str(arg.class_name))
		elif arg.type == TYPE_INT and value is float and is_finite(value) and value == floor(value):
			args[i] = int(value)
		elif arg.type == TYPE_FLOAT and value is int:
			args[i] = float(value)
		elif arg.type == TYPE_NODE_PATH and value is String:
			args[i] = NodePath(value)
		elif arg.type == TYPE_STRING_NAME and value is String:
			args[i] = StringName(value)
		elif arg.type == TYPE_STRING and (value is StringName or value is NodePath):
			args[i] = str(value)
		elif arg.type != typeof(value):
			return fail("Argument %s expects %s, got %s" % [arg.name,type_string(arg.type),type_string(typeof(value))])
	return args

func _guard_path(path):
	if not path is String or not path.begins_with("res://"):
		return fail("File operations require an explicit res:// project path")
	var dir = DirAccess.open("res://")
	var part_path = ""
	for part in path.trim_prefix("res://").split("/",false):
		var folded = part.to_lower()
		if part.begins_with(".") or "\\" in part or ":" in part or _sensitive(part):
			return fail("Hidden, sensitive or invalid path")
		for fragment in ["enc","vault","pass","truststore","cert","crt","csr"]:
			if fragment in folded:
				return fail("Sensitive file name")
		if folded.get_extension() in ["env","key","pem","p12","pfx","cer","der","pub","jks","p8","sqlite","sqlite3","db"]:
			return fail("Protected file type")
		if folded.begins_with("id_") or folded in ["known_hosts","authorized_keys","export_presets.cfg"]:
			return fail("Protected file name")
		part_path = part_path.path_join(part)
		if dir.is_link(part_path):
			return fail("Symlinks are excluded")
	return true

func _guard_files(kind,entry,args):
	if kind in ["FileAccess","DirAccess","ResourceLoader","ResourceSaver","ConfigFile","Image",
			"Resource","EditorInterface","ZipPacker","ZIPReader","PCKPacker","ProjectSettings",
			"EditorFileSystem","XMLParser","FontFile","AudioStreamWAV","AudioStreamOggVorbis",
			"AudioStreamMP3","GLTFDocument","SceneTree"] or ClassDB.is_parent_class(kind,"Resource"):
		for i in mini(args.size(),entry.args.size()):
			var key = str(entry.args[i].name)
			if entry.args[i].type != TYPE_STRING or args[i] == "":
				continue
			if key in ["path","file","filename","from","to","source_file","directory","dir","file_name"] or key.ends_with("_path"):
				if not _guard_path(args[i]):
					return false
	return true

func _validate_signature(kind, method, wants_static):
	if not _signatures.has(kind):
		_signatures[kind] = {}
	var methods = _signatures[kind]
	if not methods.has(method):
		methods[method] = Reflection.signature(kind,method)
	var entry = methods[method]
	if entry.is_empty():
		return fail("Unknown engine method %s.%s" % [kind,method])
	var route = Reflection.route(kind,entry)
	if route != ("static" if wants_static else "instance"):
		return fail("%s.%s requires route: %s" % [kind,method,route])
	return entry

func _checked_result(entry, result):
	if entry["return"].class_name == &"Error" and result != OK:
		return fail("%s: %s" % [entry.name, error_string(result)])
	return result

func native_method(obj, method, raw):
	var kind = obj.get_class()
	if method == "free":
		if not raw.is_empty() or obj is RefCounted or (obj is Node and (obj.get_parent() or obj.is_inside_tree())):
			return fail("free needs a detached, bridge-owned Object and no arguments")
		if obj not in _owned and not (registry and registry.owns(client_id,obj)):
			return fail("Cannot free an object owned by the engine or another client")
		obj.free()
		return
	if kind == "EditorInterface" and method == "restart_editor":
		return fail("Use editor action restart to acknowledge shutdown before restarting")
	var entry = _validate_signature(kind,method,false)
	if not problem.is_empty():
		return
	var args = _arguments(entry,raw)
	if not problem.is_empty():
		return
	if not _guard_files(kind,entry,args):
		return
	if obj is Script and method == "reload" and not _guard_path(obj.resource_path):
		return
	if kind == "Marshalls" and method == "base64_to_variant" and args.size() > 1 and args[1]:
		return fail("Object deserialization is not allowed")
	if obj is Expression and method == "execute":
		if args.size() > 1 and args[1] != null:
			return fail("Expression base objects are not allowed")
		args = [args[0] if not args.is_empty() else [],null,false,true]
	if method in Reflection.FORWARD:
		var name = str(args[0])
		if name in Reflection.FORWARD or name in Reflection.PROPERTIES or kind in ["ClassDB","Expression","Marshalls"]:
			return fail("Use the direct native operation")
		var nested = _validate_signature(kind,name,false)
		if not problem.is_empty():
			return
		var forwarded = args[1] if method == "callv" else args.slice(1)
		if not _guard_files(kind,nested,forwarded):
			return
		if kind in ["ProjectSettings","EditorSettings"]:
			return fail("Use the direct setting method")
	if method in Reflection.PROPERTIES and not _property_access(obj,str(args[0])):
		return
	if kind == "ClassDB":
		match method:
			"instantiate": return _create(str(args[0]),{})
			"class_call_static": return _static(str(args[0]),str(args[1]),raw.slice(2))
			"class_get_property","class_set_property":
				if not _property_access(args[0],args[1]):
					return
	if kind in ["ProjectSettings","EditorSettings"] and not args.is_empty() and _sensitive(str(args[0])):
		return fail("Sensitive setting is not available")
	if method == "queue_free" and (obj == _root or obj == _editor or obj == _refs.get("window") or obj == _refs.get("plugin")):
		return fail("Use scene or lifecycle tools for root objects")
	if not entry.flags & METHOD_FLAG_CONST:
		_mark_edited(obj)
	var result = obj.callv(method,args)
	if obj is PackedScene and method == "instantiate" and result is Node:
		_owned.append(result)
	if obj is Node and method == "duplicate" and result is Node:
		_owned.append(result)
	return _checked_result(entry,result)

func _static(kind,method,raw):
	if Reflection.type_id(kind) > 0 and kind != "Object":
		if kind == "Callable" and method == "create":
			return decode({"$type":"Callable","args":raw})
		return _builtin(Reflection.builtin_default(Reflection.type_id(kind)),method,raw)
	var entry = _validate_signature(kind,method,true)
	if not problem.is_empty():
		return
	var args = _arguments(entry,raw)
	if not problem.is_empty():
		return
	if not _guard_files(kind,entry,args):
		return
	return _checked_result(entry,ClassDB.callv("class_call_static",[kind,method]+args))

func _builtin(obj,method,raw):
	if obj == null:
		return fail("No receiver for " + method)
	var args = decode(raw)
	if not problem.is_empty():
		return
	var callable = Callable.create(obj,method)
	if not callable.is_valid():
		return fail("Unknown builtin method " + method)
	return callable.callv(args)

func _expression(name,raw):
	var expr = Reflection.expression(name,raw.size())
	if expr == null:
		return fail("Unavailable utility or constructor: " + name)
	return _execute(expr,raw)

func _operator(symbol,raw):
	# Expression does not parse unary plus or bitwise complement in Godot 4.8.
	if symbol in ["unary+","~"] and raw.size() == 1:
		var value = decode(raw[0])
		if symbol == "~" and value is int:
			return ~value
		if symbol == "unary+" and typeof(value) in [TYPE_INT,TYPE_FLOAT,TYPE_VECTOR2,TYPE_VECTOR2I,
				TYPE_VECTOR3,TYPE_VECTOR3I,TYPE_VECTOR4,TYPE_VECTOR4I,TYPE_COLOR,TYPE_PLANE,TYPE_QUATERNION]:
			return +value
		return fail("Invalid operand for " + symbol)
	var unary = {"unary-":"-","not":"not "}
	var binary = ["+","-","*","/","%","**","==","!=","<",">","<=",">=","<<",">>","&","|","^","and","or","in"]
	var pattern
	if symbol in unary and raw.size() == 1:
		pattern = unary[symbol] + "$0"
	elif symbol == "xor" and raw.size() == 2:
		pattern = "(not $0) != (not $1)"
	elif symbol in binary and raw.size() == 2:
		pattern = "$0 " + symbol + " $1"
	else:
		return fail("Unsupported operator or arity")
	var expr = Expression.new()
	if expr.parse(pattern) != OK:
		return fail(expr.get_error_text())
	return _execute(expr,raw)

func _execute(expr,raw):
	var args = decode(raw)
	if not problem.is_empty():
		return
	var result = expr.execute(args,null,false,true)
	if expr.has_execute_failed():
		return fail(expr.get_error_text())
	return result
