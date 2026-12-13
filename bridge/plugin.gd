@tool
extends EditorPlugin

const Bridge = preload("live.gd")
var bridge

func _enter_tree():
	for flag in ["--import","--export-pack","--export-debug","--export-release","--build-solutions"]:
		if flag in OS.get_cmdline_args():
			return
	bridge = Bridge.new()
	bridge.start(get_tree(), EditorInterface)
	add_child(bridge)

func _exit_tree():
	if is_instance_valid(bridge):
		bridge.free()
