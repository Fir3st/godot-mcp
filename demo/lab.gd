extends Node2D

var clicks := 0

func _ready() -> void:
	print("Lab ready")

func _input(event: InputEvent) -> void:
	if event.is_action_pressed("ui_accept"):
		clicks += 1
		$Title.text = "Count %d" % clicks
		print("Count ", clicks)
