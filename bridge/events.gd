@tool
extends Logger

var _guard := Mutex.new()
var _events := []
var _dropped := 0
var _first_error := ""
var trace := ""

func _log_error(function: String, file: String, line: int, code: String, rationale: String,
		_editor_notify: bool, error_type: int, script_backtraces: Array[ScriptBacktrace]) -> void:
	var frames := []
	for stack in script_backtraces:
		for i in mini(stack.get_frame_count(),16):
			frames.append({"file":stack.get_frame_file(i),"line":stack.get_frame_line(i),
				"function":stack.get_frame_function(i)})
	_record({"level":"warning" if error_type == ERROR_TYPE_WARNING else "error",
		"message":(rationale if not rationale.is_empty() else code).left(2048),
		"file":file,"line":line,"function":function,"frames":frames,"kind":error_type})

func _log_message(message: String, error: bool) -> void:
	_record({"level":"error" if error else "info","message":message.left(2048)})

func _record(event):
	_guard.lock()
	if event.level == "error" and _first_error.is_empty():
		_first_error = event.message if not event.message.is_empty() else "Engine error"
	if _events.size() < 256:
		event.trace = trace
		event.ticks_ms = Time.get_ticks_msec()
		_events.append(event)
	else:
		_dropped += 1
	_guard.unlock()

func first_error() -> String:
	_guard.lock()
	var message = _first_error
	_guard.unlock()
	return message

func take(next_trace: String):
	_guard.lock()
	var result = _events
	_events = []
	_first_error = ""
	trace = next_trace
	if _dropped:
		result.append({"level":"warning","message":"Dropped %d bridge events, see process log" % _dropped})
		_dropped = 0
	_guard.unlock()
	return result
