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

func _run_scene(_scene: String, args: PackedStringArray) -> PackedStringArray:
	# EditorRun launches another process and does not inherit the display.
	if not is_instance_valid(bridge):
		return args
	var background := DisplayServer.get_name() in ["headless","embedded"]
	if (bridge.launching_play or background) and not args.has("--headless"):
		args.insert(0,"--headless")
	return args

func _exit_tree():
	if is_instance_valid(bridge):
		bridge.free()
