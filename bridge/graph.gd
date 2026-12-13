@tool
extends RefCounted

var v
var undo
var root

func _init(values, scene, editor = null):
	v = values
	root = scene
	if editor:
		undo = editor.get_editor_undo_redo()

func make_node(kind, label):
	if not ClassDB.is_parent_class(kind, "Node") or not ClassDB.can_instantiate(kind):
		return v.fail("Not an instantiable Node: " + kind)
	if label.is_empty() or label.validate_node_name() != label:
		return v.fail("Invalid node name")
	var obj = ClassDB.instantiate(kind)
	obj.name = label
	return obj

func instance(path):
	var packed = ResourceLoader.load(path)
	if not packed is PackedScene or not packed.can_instantiate():
		return v.fail("Invalid scene " + path)
	return packed.instantiate(PackedScene.GEN_EDIT_STATE_INSTANCE)

func _begin(label):
	if undo:
		undo.create_action("MCP " + label,UndoRedo.MERGE_DISABLE,root)

func _commit():
	if undo:
		undo.commit_action()

func _change(obj, method, args, inverse, previous):
	if undo:
		undo.callv("add_do_method",[obj,method]+args)
		undo.callv("add_undo_method",[obj,inverse]+previous)
	else:
		obj.callv(method,args)

func _add(parent, child, label, own_children = false):
	if child == null:
		return
	if not v.problem.is_empty() or label.is_empty() or label.validate_node_name() != label or parent.has_node(NodePath(label)):
		child.free()
		v.fail("Invalid or duplicate child name " + label)
		return
	child.name = label
	_begin("add " + label)
	_change(parent,"add_child",[child],"remove_child",[child])
	if undo:
		undo.add_do_method(child,"set_owner",root)
		undo.add_do_reference(child)
	else:
		child.owner = root
	if own_children:
		_own_copy(child)
	_commit()

func _edit_properties(obj, props):
	if not undo:
		v.assign(obj,props)
		return
	var changes = {}
	for key in props:
		if key in ["name","owner","scene_file_path"]:
			v.fail("Use a structural operation for " + key)
			return
		changes[key] = v.property_value(obj,key,props[key])
	if not v.problem.is_empty():
		return
	_begin("edit " + str(obj.name))
	for key in changes:
		undo.add_do_property(obj,key,changes[key])
		undo.add_undo_property(obj,key,obj.get(key))
	_commit()

func _connection(obj, op):
	var target = v.find(root,op.target)
	if target == null:
		return
	var callback = Callable(target,op.method)
	if not obj.has_signal(op.signal):
		v.fail("Unknown signal " + op.signal)
		return
	var connected = obj.is_connected(op.signal,callback)
	if connected == (op.op == "connect"):
		v.fail("Connection already exists" if connected else "Connection not found")
		return
	_begin(op.op)
	if connected:
		_change(obj,"disconnect",[op.signal,callback],"connect",[op.signal,callback,CONNECT_PERSIST])
	else:
		_change(obj,"connect",[op.signal,callback,CONNECT_PERSIST],"disconnect",[op.signal,callback])
	_commit()

func _owned(obj):
	var nodes = [obj]
	for child in obj.find_children("*","",true,false):
		if child.owner == root:
			nodes.append(child)
	return nodes

func _structural(obj, op):
	if obj == root or (obj.owner != root and not obj.is_inside_tree()):
		v.fail("Structural edit needs a child owned by this scene")
		return
	if undo and obj.owner != root:
		v.fail("Edit the source of the instanced scene")
		return
	var parent = obj.get_parent()
	var index = obj.get_index()
	match op.op:
		"remove":
			if not undo:
				obj.free()
				return
			_begin("remove " + str(obj.name))
			_change(parent,"remove_child",[obj],"add_child",[obj])
			undo.add_undo_method(parent,"move_child",obj,index)
			for item in _owned(obj):
				undo.add_undo_method(item,"set_owner",root)
			undo.add_undo_reference(obj)
			_commit()
		"duplicate":
			var copy = obj.duplicate()
			_add(parent,copy,op.name,true)
		"move":
			if int(op.index) >= parent.get_child_count():
				v.fail("Index out of bounds")
				return
			_begin("move")
			_change(parent,"move_child",[obj,int(op.index)],"move_child",[obj,index])
			_commit()
		"reparent":
			var dest = v.find(root,op.target)
			if dest == null:
				return
			if dest == obj or obj.is_ancestor_of(dest) or dest.has_node(NodePath(obj.name)):
				v.fail("Cycle or duplicate name")
				return
			var owned = _owned(obj)
			_begin("reparent")
			_change(obj,"reparent",[dest,false],"reparent",[parent,false])
			if undo:
				undo.add_undo_method(parent,"move_child",obj,index)
			for item in owned:
				_change(item,"set_owner",[root],"set_owner",[root])
			_commit()

func _own_copy(obj):
	if obj.scene_file_path.is_empty():
		for child in obj.get_children():
			if undo:
				undo.add_do_method(child,"set_owner",root)
			else:
				child.owner = root
			_own_copy(child)

func apply(op):
	var obj = v.find(root,op.get("node","."))
	if obj == null:
		return
	match op.op:
		"add", "instance":
			var child
			if op.op == "add":
				child = make_node(op["class"], op.name)
			else:
				child = instance(op.path)
			if child != null:
				v.assign(child, op.get("props",{}))
				_add(obj, child, op.name)
		"set": _edit_properties(obj,op.props)
		"script": _edit_properties(obj,{"script":{"$load":op.path} if op.has("path") else null})
		"group":
			var remove = op.get("remove",false)
			if obj.is_in_group(op.name) == remove:
				_begin("group " + op.name)
				if remove:
					_change(obj,"remove_from_group",[op.name],"add_to_group",[op.name,true])
				else:
					_change(obj,"add_to_group",[op.name,true],"remove_from_group",[op.name])
				_commit()
		"connect", "disconnect": _connection(obj,op)
		"rename":
			if op.name.is_empty() or op.name.validate_node_name() != op.name or (obj != root and obj.get_parent().has_node(NodePath(op.name))):
				v.fail("Duplicate or invalid name")
				return
			_begin("rename")
			_change(obj,"set_name",[op.name],"set_name",[obj.name])
			_commit()
		"remove", "duplicate", "reparent", "move": _structural(obj,op)
		_: v.fail("Unknown operation " + op.op)
