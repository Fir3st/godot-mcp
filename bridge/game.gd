extends SceneTree

const Bridge = preload("live.gd")

func _initialize():
	var bridge = Bridge.new()
	bridge.start(self, null)
	root.add_child(bridge)
