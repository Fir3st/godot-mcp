@tool
extends RefCounted

# JSON leaves use Godot constructors without evaluating user strings as expressions.
var problem := ""
var edited := false
var _refs := {}
const Reflection = preload("reflection.gd")
var registry
var client_id := ""
var typed_output := false
const WIDTHS = {"Vector2":2,"Vector2i":2,"Vector3":3,"Vector3i":3,"Vector4":4,"Vector4i":4,
	"Quaternion":4,"Plane":4,"Color":4,"Rect2":4,"Rect2i":4,"Transform2D":6,"Transform3D":12,
	"Basis":9,"Projection":16,"AABB":6}
const STRIDES = {"PackedByteArray":1,"PackedInt32Array":1,"PackedInt64Array":1,"PackedFloat32Array":1,
	"PackedFloat64Array":1,"PackedVector2Array":2,"PackedVector3Array":3,"PackedVector4Array":4,
	"PackedColorArray":4,"PackedStringArray":1}

func fail(message: String):
	if problem.is_empty():
		problem = message
	return null

func decode(value):
	if value is Array:
		return value.map(decode)
	if not value is Dictionary:
		return value
	if value.has("$handle"):
		if not registry or not value["$handle"] is String:
			return fail("A persistent handle requires a live target")
		return registry.lookup(client_id,value["$handle"],self)
	if value.has("$ref"):
		if not value["$ref"] is String or not _refs.has(value["$ref"]):
			return fail("Unknown object reference")
		return _refs[value["$ref"]]
	if value.has("$load"):
		var resource = ResourceLoader.load(value["$load"])
		if resource == null:
			return fail("Could not load %s" % value["$load"])
		return resource
	if value.has("$new"):
		var kind = value["$new"]
		if not kind is String or ClassDB.is_parent_class(kind, "Script") or not ClassDB.is_parent_class(kind, "Resource") or not ClassDB.can_instantiate(kind):
			return fail("Expected an instantiable resource class")
		var resource = ClassDB.instantiate(kind)
		assign(resource, value.get("props", {}))
		return resource
	if value.has("$type"):
		var a = value.get("args", [])
		if not a is Array:
			return fail("Expected args array")
		var kind = value["$type"]
		if kind in ["Array","Dictionary"]:
			return _collection(kind,value,a)
		if kind == "RID" and a.is_empty():
			return RID()
		if kind in ["Callable","Signal"]:
			if a.is_empty():
				return Callable() if kind == "Callable" else Signal()
			if a.size() != 2:
				return fail("Callable/Signal expects an object and a member name")
			var receiver = decode(a[0])
			var member = decode(a[1])
			if not member is String and not member is StringName:
				return fail("Invalid callback member")
			if kind == "Callable" and typeof(receiver) not in [TYPE_OBJECT,TYPE_NIL]:
				var builtin = Callable.create(receiver,member)
				if not builtin.is_valid():
					return fail("Invalid builtin callback")
				return builtin
			if typeof(receiver) != TYPE_OBJECT or not is_instance_valid(receiver):
				return fail("Invalid callback receiver")
			if kind == "Signal":
				if not receiver.has_signal(member):
					return fail("Signal not found")
				return Signal(receiver,member)
			var entry = Reflection.signature(receiver.get_class(),member)
			if entry.is_empty() or Reflection.route(receiver.get_class(),entry) != "instance" or member in Reflection.FORWARD:
				return fail("Expected a native instance callback. Use game_call for project logic.")
			return Callable(receiver,member)
		if kind == "float" and a.size() == 1:
			match str(a[0]).to_lower():
				"inf","+inf": return INF
				"-inf": return -INF
				"nan": return NAN
			if str(a[0]).is_valid_float():
				return float(a[0])
			return fail("Invalid float")
		if kind == "PackedInt64Array":
			var ints := PackedInt64Array()
			for item in a:
				if not str(item).is_valid_int():
					return fail("Invalid packed integer")
				ints.append(int(item))
			return ints
		if kind in ["StringName", "NodePath"] and a.size() == 1 and a[0] is String:
			return NodePath(a[0]) if kind == "NodePath" else StringName(a[0])
		if kind == "Color" and a.size() == 3:
			a = a + [1.0]
		if kind == "int" and a.size() == 1 and str(a[0]).is_valid_int():
			var number = int(a[0])
			if str(number) != str(a[0]):
				return fail("Expected a canonical signed 64-bit integer")
			return number
		if not kind is String or not (WIDTHS.has(kind) or STRIDES.has(kind)):
			return fail("Unknown Variant type")
		if WIDTHS.has(kind) and a.size() != WIDTHS[kind]:
			return fail("Wrong number of components for " + kind)
		if STRIDES.has(kind) and a.size() % STRIDES[kind] != 0:
			return fail("Incomplete element in " + kind)
		for i in a.size():
			var item = a[i]
			if kind == "PackedStringArray":
				if not item is String:
					return fail("Expected string")
			elif item is String and item in ["inf","-inf","nan"] and not kind.ends_with("i") and not kind.begins_with("PackedInt") and kind != "PackedByteArray":
				a[i] = decode({"$type":"float","args":[item]})
			elif not (item is int or item is float):
				return fail("Expected numeric constructor arguments")
		var variant = JSON.to_native({"type":kind,"args":a},false)
		if type_string(typeof(variant)) != kind:
			return fail("Invalid constructor for " + kind)
		return variant
	var result = {}
	for key in value:
		result[key] = decode(value[key])
	return result

func _type_info(kind) -> Variant:
	if not kind is String:
		return fail("Expected a type name")
	var id = Reflection.type_id(kind)
	if id >= 0:
		return [id,&""]
	if ClassDB.class_exists(kind):
		return [TYPE_OBJECT,StringName(kind)]
	return fail("Unknown element type " + kind)

func _collection(kind,spec,items):
	if kind == "Array":
		var elem: Variant = _type_info(spec.get("element","Variant"))
		if elem == null:
			return
		var values = items.map(decode)
		if elem[0] == TYPE_NIL:
			return values
		return Array(values,elem[0],elem[1],null)
	var kt: Variant = _type_info(spec.get("key","Variant"))
	var vt: Variant = _type_info(spec.get("value","Variant"))
	if kt == null or vt == null:
		return
	var entries = {}
	for pair in items:
		if not pair is Array or pair.size() != 2:
			return fail("Dictionary expects [key,value] pairs")
		entries[decode(pair[0])] = decode(pair[1])
	if kt[0] == TYPE_NIL and vt[0] == TYPE_NIL:
		return entries
	return Dictionary(entries,kt[0],kt[1],null,vt[0],vt[1],null)

func _type_name(id,kind):
	if id == TYPE_OBJECT and not str(kind).is_empty():
		return str(kind)
	return "Variant" if id == TYPE_NIL else type_string(id)

func encode(value, depth := 0):
	if depth > 8:
		return {"$cut": "depth"}
	match typeof(value):
		TYPE_NIL, TYPE_BOOL, TYPE_STRING: return value
		TYPE_INT: return {"$type":"int","args":[str(value)]} if value < -9007199254740991 or value > 9007199254740991 else value
		TYPE_FLOAT: return value if is_finite(value) else {"$type":"float","args":[str(value)]}
		TYPE_RID: return {"$type":"RID","id":str(value.get_id()),"valid":value.is_valid()}
		TYPE_CALLABLE: return {"$type":"Callable","method":str(value.get_method()),"valid":value.is_valid()}
		TYPE_SIGNAL: return {"$type":"Signal","name":str(value.get_name())}
		TYPE_NODE_PATH, TYPE_STRING_NAME:
			return {"$type": type_string(typeof(value)), "args": [str(value)]}
		TYPE_OBJECT:
			if not is_instance_valid(value):
				return null
			if value is Resource:
				return {"class":value.get_class(), "path":value.resource_path, "name":value.resource_name}
			if value is Node and value.is_inside_tree():
				return {"class":value.get_class(), "node":str(value.get_path())}
			return {"class":value.get_class()}
		TYPE_DICTIONARY:
			if typed_output and (value.is_typed() or value.keys().any(func(k): return not k is String)):
				var encoded = {"$type":"Dictionary","args":[],
					"key":_type_name(value.get_typed_key_builtin(),value.get_typed_key_class_name()),
					"value":_type_name(value.get_typed_value_builtin(),value.get_typed_value_class_name())}
				for key in value:
					if encoded.args.size() >= 512:
						encoded["$cut"] = value.size()
						break
					encoded.args.append([encode(key,depth+1),encode(value[key],depth+1)])
				return encoded
			var out = {}
			for key in value:
				if out.size() >= 512:
					out["$cut"] = value.size()
					break
				out[str(key)] = encode(value[key], depth + 1)
			return out
		_:
			var kind = type_string(typeof(value))
			if STRIDES.has(kind) and value.size() > 1024:
				return {"$type":kind, "$cut":value.size()}
			if kind == "PackedInt64Array":
				return {"$type":kind,"args":Array(value).map(func(n): return str(n))}
			if WIDTHS.has(kind) or STRIDES.has(kind):
				var data = JSON.from_native(value,false)
				for i in data.args.size():
					if data.args[i] is float and not is_finite(data.args[i]):
						data.args[i] = str(data.args[i])
				return {"$type":kind,"args":data.args}
			if value is Array:
				var out = []
				for index in mini(value.size(), 1024):
					out.append(encode(value[index], depth + 1))
				if value.size() > 1024:
					out.append({"$cut":value.size()})
				if typed_output and value.is_typed():
					return {"$type":"Array","element":_type_name(value.get_typed_builtin(),value.get_typed_class_name()),"args":out}
				return out
			return {"$type":type_string(typeof(value)), "value":str(value)}

func property_value(obj, key, raw):
	if obj is Script and key == "source_code":
		return fail("Use the revision-checked script file tools")
	for item in obj.get_property_list():
		if item.name != key or item.usage & (PROPERTY_USAGE_CATEGORY | PROPERTY_USAGE_GROUP | PROPERTY_USAGE_SUBGROUP):
			continue
		if item.usage & PROPERTY_USAGE_READ_ONLY:
			return fail("Read-only property: " + key)
		var value = decode(raw)
		if item.type == TYPE_INT and value is float and value == floor(value):
			value = int(value)
		elif item.type == TYPE_FLOAT and value is int:
			value = float(value)
		elif item.type == TYPE_STRING_NAME and value is String:
			value = StringName(value)
		elif item.type == TYPE_NODE_PATH and value is String:
			value = NodePath(value)
		elif item.type == TYPE_OBJECT and value == null:
			return null
		elif item.type != TYPE_NIL and item.type != typeof(value):
			return fail("Property %s expects %s, got %s" % [key, type_string(item.type), type_string(typeof(value))])
		if item.type == TYPE_OBJECT and item.class_name != &"" and ClassDB.class_exists(item.class_name) and not value.is_class(item.class_name):
			return fail("Wrong resource type for " + key)
		return value
	return fail("Unknown property %s.%s" % [obj.get_class(), key])

func assign(obj, props):
	if not props is Dictionary:
		fail("Expected props object")
		return
	for key in props:
		if obj is Node and key in ["name","owner","scene_file_path"]:
			fail("Use structural operations for " + key)
			return
		var value = property_value(obj, key, props[key])
		if not problem.is_empty():
			return
		obj.set(key, value)

func inspect(obj, keys: Array):
	var out = {}
	if keys.is_empty():
		for item in obj.get_property_list():
			if item.usage & PROPERTY_USAGE_STORAGE:
				out[item.name] = encode(obj.get(item.name))
	else:
		for key in keys:
			if not key in obj:
				fail("Unknown property " + key)
				break
			out[key] = encode(obj.get(key))
	return out

func find(root, path):
	if root == null:
		return fail("No current scene")
	if not path is String or path.begins_with("/") or ".." in path.split("/") or ":" in path:
		return fail("Expected path relative to scene root")
	var target = root.get_node_or_null(NodePath(path))
	if target == null:
		return fail("Node not found: " + path)
	return target

func describe(root, args):
	var start = find(root, args.get("node","."))
	if start == null:
		return {}
	var pending = [[start, 0]]
	var nodes = []
	var offset = int(args.get("offset",0))
	var limit = int(args.get("limit",100))
	var depth = int(args.get("depth",64))
	while not pending.is_empty():
		var pair = pending.pop_back()
		var obj = pair[0]
		if offset > 0:
			offset -= 1
		else:
			var info = {"node":str(root.get_path_to(obj)), "class":obj.get_class(),
				"children":obj.get_child_count(), "groups":Array(obj.get_groups()).filter(func(g): return not str(g).begins_with("_"))}
			if obj.get_script():
				info.script = obj.get_script().resource_path
			if not obj.scene_file_path.is_empty():
				info.scene = obj.scene_file_path
			if args.has("properties"):
				info.props = inspect(obj, args.properties)
			if args.get("signals",false):
				info.connections = []
				for sig in obj.get_signal_list():
					for conn in obj.get_signal_connection_list(sig.name):
						var to = conn.callable.get_object()
						if to is Node and (to == root or root.is_ancestor_of(to)):
							info.connections.append({"signal":sig.name,"target":str(root.get_path_to(to)),"method":conn.callable.get_method()})
			nodes.append(info)
		if pair[1] < depth:
			for i in range(obj.get_child_count()-1, -1, -1):
				pending.append([obj.get_child(i), pair[1]+1])
		if nodes.size() >= limit or not problem.is_empty():
			break
	return {"nodes":nodes, "next":int(args.get("offset",0))+limit if not pending.is_empty() else null}

func run_task(args, tree, scene, editor):
	if FileAccess.get_sha256(args.path) != args.expected:
		return fail("Task revision changed")
	var script = ResourceLoader.load(args.path,"GDScript",ResourceLoader.CACHE_MODE_IGNORE)
	if not script is GDScript or script.get_instance_base_type() != &"RefCounted" or not script.is_tool() or not script.can_instantiate():
		return fail("Expected an @tool script extending RefCounted")
	var task = script.new()
	if not task.has_method("run"):
		return fail("Missing run(tree,scene,editor,data)")
	var data = decode(args.get("data",{}))
	if not problem.is_empty():
		return
	var result = await task.run(tree,scene,editor,data)
	var output = {"value":encode(result)}
	if args.get("keep",false) and registry:
		output.handle = registry.retain(client_id,result,self)
	return output
