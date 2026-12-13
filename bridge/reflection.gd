@tool
extends RefCounted

# Query and dispatch share the same route decision, including the reasons why
# calling a method would require a callback or another engine context.
const RESTRICTED = {
	"OS": ["get_environment","has_environment","set_environment","unset_environment",
		"execute","execute_with_pipe","create_process","create_instance","kill","shell_open",
		"shell_show_in_file_manager","get_system_ca_certificates","get_cmdline_args","get_cmdline_user_args"],
	"DisplayServer": ["clipboard_get","clipboard_get_primary","clipboard_get_image"],
	"FileAccess": ["open_encrypted","open_encrypted_with_pass"],
	"Script": ["set_source_code"],
	"GDScript": ["new"],
	"ConfigFile": ["load_encrypted","load_encrypted_pass","save_encrypted","save_encrypted_pass"]
}
const NO_UTILITY = ["bytes_to_var_with_objects","var_to_bytes_with_objects"]
const FORWARD = ["call","callv","call_deferred","call_thread_safe","call_deferred_thread_group"]
const PROPERTIES = ["get","set","get_indexed","set_indexed","set_deferred","set_thread_safe",
	"set_deferred_thread_group"]

static func needs_editor(kind):
	return not Engine.is_editor_hint() and ClassDB.class_get_api_type(kind) in [
		ClassDB.API_EDITOR,ClassDB.API_EDITOR_EXTENSION]

static func constructible(kind):
	return ClassDB.can_instantiate(kind) and not Engine.has_singleton(kind) and not needs_editor(kind)

static func restricted(kind, method):
	for owner in RESTRICTED:
		if method in RESTRICTED[owner] and (kind == owner or ClassDB.is_parent_class(kind,owner)):
			return true
	return false

static func route(kind, entry):
	if entry.flags & METHOD_FLAG_VIRTUAL:
		return "callback"
	if restricted(kind,entry.name):
		return "restricted"
	if needs_editor(kind):
		return "needs_editor"
	if entry.name == &"free" or (kind == "EditorInterface" and entry.name == &"restart_editor"):
		return "lifecycle"
	if not ClassDB.class_has_method(kind,entry.name):
		return "not_bound"
	if entry.flags & METHOD_FLAG_STATIC:
		return "static"
	return "instance"

static func signature(kind, method):
	if not ClassDB.class_exists(kind):
		return {}
	# Traverse declaring classes rather than building the inherited list for
	# every method, especially for controls with several hundred inherited methods.
	while not kind.is_empty():
		if ClassDB.class_has_method(kind,method,true):
			for entry in ClassDB.class_get_method_list(kind,true):
				if entry.name == method:
					return entry
		kind = ClassDB.get_parent_class(kind)
	return {}

static func services():
	var names = Array(Engine.get_singleton_list())
	if not Engine.is_editor_hint():
		names.erase("EditorInterface")
	elif not names.has("EditorInterface"):
		names.append("EditorInterface")
	names.sort()
	return names

static func describe(a, v):
	var kind = a.get("class","")
	var needle = a.get("filter","").to_lower()
	var result = {"items":[]}
	var local = not a.get("inherited",true)
	var section = a.get("section","properties")
	if section == "services" or kind.is_empty():
		var names = services() if section == "services" else ClassDB.get_class_list()
		for label in names:
			if needle.is_empty() or needle in label.to_lower():
				result.items.append(label)
	else:
		if not ClassDB.class_exists(kind):
			return v.fail("Unknown class " + kind)
		result.parent = ClassDB.get_parent_class(kind)
		result.creatable = constructible(kind)
		result.api_type = ClassDB.class_get_api_type(kind)
		result.singleton = kind in services()
		var entries
		match section:
			"methods": entries = ClassDB.class_get_method_list(kind,local)
			"signals": entries = ClassDB.class_get_signal_list(kind,local)
			"constants","enums","children":
				entries = []
				if section == "constants":
					for key in ClassDB.class_get_integer_constant_list(kind,local):
						entries.append({"name":key,"value":ClassDB.class_get_integer_constant(kind,key)})
				elif section == "enums":
					for key in ClassDB.class_get_enum_list(kind,local):
						entries.append({"name":key,"constants":Array(ClassDB.class_get_enum_constants(kind,key,local))})
				else:
					for key in ClassDB.get_inheriters_from_class(kind):
						entries.append({"name":key})
			_: entries = ClassDB.class_get_property_list(kind,local)
		for entry in entries:
			if not needle.is_empty() and needle not in entry.name.to_lower():
				continue
			if section == "methods":
				entry.route = route(kind,entry)
				entry["return"].type_name = type_string(entry["return"].type)
			if entry.has("type"):
				entry.type_name = type_string(entry.type)
			for arg in entry.get("args",[]):
				arg.type_name = type_string(arg.type)
			# Represent metadata names as plain strings even when Godot uses StringName.
			entry.name = str(entry.name)
			result.items.append(v.encode(entry))
	var offset = int(a.get("offset",0))
	var end = offset + int(a.get("limit",100))
	result.total = result.items.size()
	result.items = result.items.slice(offset,end)
	result.next = end if end < result.total else null
	return result

static func expression(symbol: String, arity: int):
	# A validated identifier and positional slots only. Never interpolate a
	# string argument or accept expressions as input.
	if not symbol.is_valid_ascii_identifier() or symbol in NO_UTILITY:
		return null
	var slots = PackedStringArray()
	for i in arity:
		slots.append("$" + str(i))
	var expr = Expression.new()
	if expr.parse(symbol + "(" + ",".join(slots) + ")") != OK:
		return null
	return expr

static func type_id(kind):
	if kind == "Variant":
		return TYPE_NIL
	for i in TYPE_MAX:
		if type_string(i) == kind:
			return i
	return -1

static func builtin_default(id):
	match id:
		TYPE_NIL: return null
		TYPE_CALLABLE: return Callable()
		TYPE_SIGNAL: return Signal()
		TYPE_RID: return RID()
		TYPE_OBJECT: return null
	return type_convert(null,id)

static func audit(manifest):
	var classes = {}
	var counts = {"signals":0,"properties":0,"constants":0,"enums":0}
	for kind in ClassDB.get_class_list():
		counts.signals += ClassDB.class_get_signal_list(kind,true).size()
		counts.constants += ClassDB.class_get_integer_constant_list(kind,true).size()
		counts.enums += ClassDB.class_get_enum_list(kind,true).size()
		for prop in ClassDB.class_get_property_list(kind,true):
			if not prop.usage & (PROPERTY_USAGE_CATEGORY | PROPERTY_USAGE_GROUP | PROPERTY_USAGE_SUBGROUP):
				counts.properties += 1
		var by_route = {}
		for entry in ClassDB.class_get_method_list(kind,true):
			var way = route(kind,entry)
			if not by_route.has(way):
				by_route[way] = []
			by_route[way].append(str(entry.name))
		classes[kind] = {"routes":by_route,"constructible":constructible(kind)}
	var builtins = {}
	for kind in manifest.builtins:
		var id = type_id(kind)
		var data = {"callable":[],"unavailable":[]}
		if id > 0:
			var receiver = builtin_default(id)
			for method in manifest.builtins[kind]:
				if Callable.create(receiver,method).is_valid():
					data.callable.append(method)
				else:
					data.unavailable.append(method)
		else:
			data.unavailable = manifest.builtins[kind]
		builtins[kind] = data
	var utilities = {}
	for method in manifest.utilities:
		if method in NO_UTILITY:
			utilities[method] = "restricted"
		elif expression(method,int(manifest.utilities[method])) != null:
			utilities[method] = "utility"
		else:
			utilities[method] = "fallback"
	return {"classes":classes,"services":services(),"utilities":utilities,"builtins":builtins,"members":counts,
		"version":Engine.get_version_info().string,"editor":Engine.is_editor_hint()}
