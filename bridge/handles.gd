@tool
extends RefCounted

# RefCounted values are pinned. A handle to a Node does not keep a freed node
# alive. Only detached, explicitly constructed objects belong to this registry.
var _clients := {}
var _serial := 0
var _count := 0
var _prefix: String
const MAX_TOTAL = 2048
const MAX_CLIENT = 256
const EVENT_LIMIT = 128

func _init(session):
	_prefix = session + "/"

func _client(owner):
	if not _clients.has(owner):
		_clients[owner] = {"values":{},"events":[],"dropped":0}
	return _clients[owner]

func retain(owner, value, v):
	var state = _client(owner)
	if _count >= MAX_TOTAL or state.values.size() >= MAX_CLIENT:
		return v.fail("Handle capacity reached. Release unused handles.")
	_serial += 1
	var id = _prefix + str(_serial)
	var record = {"value":value,"type":type_string(typeof(value))}
	if typeof(value) == TYPE_OBJECT and is_instance_valid(value):
		record.type = value.get_class()
	state.values[id] = record
	_count += 1
	return id

func lookup(owner, id, v):
	if not _clients.has(owner) or not _clients[owner].values.has(id):
		return v.fail("Handle is unknown, released or belongs to another client or process")
	var value = _clients[owner].values[id].value
	if typeof(value) == TYPE_OBJECT and not is_instance_valid(value):
		return v.fail("Object no longer exists")
	return value

func holds(obj):
	for state in _clients.values():
		for record in state.values.values():
			if typeof(record.value) == TYPE_OBJECT and is_same(record.value,obj):
				return true
	return false

func owns(owner, obj):
	if _clients.has(owner):
		for record in _clients[owner].values.values():
			if record.get("owned",false) and is_same(record.value,obj):
				return true
	return false

func adopt(obj):
	for state in _clients.values():
		for record in state.values.values():
			if typeof(record.value) == TYPE_OBJECT and is_same(record.value,obj):
				record.owned = true

static func dispose(obj):
	if not is_instance_valid(obj) or obj is RefCounted:
		return
	if obj is Node and (obj.is_inside_tree() or obj.get_parent()):
		return
	obj.free()

func _release(state, id):
	var record = state.values[id]
	state.values.erase(id)
	_count -= 1
	if record.has("callback"):
		var sig = record.value
		if is_instance_valid(sig.get_object()) and sig.is_connected(record.callback):
			sig.disconnect(record.callback)
	if record.get("owned",false) and is_instance_valid(record.value):
		if holds(record.value):
			adopt(record.value)
		else:
			dispose(record.value)

func watch(owner, obj, name, v):
	if not obj.has_signal(name):
		return v.fail("Unknown signal " + name)
	var sig = Signal(obj,name)
	var id = retain(owner,sig,v)
	if id == null:
		return
	var callback = _capture.bind(owner,id)
	var state = _client(owner)
	if sig.connect(callback, Object.CONNECT_DEFERRED) != OK:
		_release(state,id)
		return v.fail("Cannot observe " + name)
	state.values[id].callback = callback
	return id

func _capture(...args):
	var id = args.pop_back()
	var owner = args.pop_back()
	if not _clients.has(owner) or not _clients[owner].values.has(id):
		return
	var state = _clients[owner]
	if state.events.size() >= EVENT_LIMIT:
		state.events.pop_front()
		state.dropped += 1
	var codec = preload("values.gd").new()
	state.events.append({"watch":id,"signal":str(state.values[id].value.get_name()),
		"frame":Engine.get_process_frames(),"args":codec.encode(args)})

func manage(owner, args, v):
	var state = _client(owner)
	match args.action:
		"events":
			var result = {"events":state.events,"dropped":state.dropped}
			state.events = []
			state.dropped = 0
			return result
		"list":
			var items = []
			for id in state.values:
				var entry = state.values[id]
				items.append({"handle":id,"type":entry.type,"watch":entry.has("callback"),
					"alive":typeof(entry.value) != TYPE_OBJECT or is_instance_valid(entry.value)})
			return {"items":items,"capacity":MAX_CLIENT}
		"release","clear":
			var ids = state.values.keys() if args.action == "clear" else args.handles
			for id in ids:
				if not state.values.has(id):
					return v.fail("Unknown handle for this client")
			for id in ids:
				_release(state,id)
			if args.action == "clear":
				_clients.erase(owner)
			return {"released":ids.size()}

func close():
	for owner in _clients.keys():
		manage(owner,{"action":"clear"},null)
