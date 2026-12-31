import com.example.jarvis.*

var failures = 0
var total = 0
fun check(name: String, actual: Any?, expected: Any?) {
    total++
    if (actual != expected) { failures++; println("FAIL  $name\n   expected: $expected\n   actual:   $actual") }
}

fun pipeline(heard: String): Pair<String?, Command> {
    val after = CommandParser.afterWakeWord(heard) ?: heard
    val ex = CommandParser.extractPasscode(after)
    return ex.passcode to CommandParser.parse(ex.text)
}

fun main() {
    // --- wake word
    check("wake1", CommandParser.afterWakeWord("Hey Jarvis, call mom"), "call mom")
    check("wake2", CommandParser.afterWakeWord("call mom Jarvis"), "call mom")
    check("wake3", CommandParser.afterWakeWord("Jarvis"), "")
    check("wake4", CommandParser.afterWakeWord("nothing here"), null)

    // --- the user's own example
    var (pc, cmd) = pipeline("Jarvis call mom the password is 124421")
    check("ex1.pc", pc, "124421"); check("ex1.cmd", cmd, Command.Call("mom"))
    pipeline("Jarvis, call mom, the password is one two four four two one").let {
        check("ex2.pc", it.first, "124421"); check("ex2.cmd", it.second, Command.Call("mom")) }
    pipeline("jarvis call mom password 1 2 4 4 2 1").let {
        check("ex3.pc", it.first, "124421"); check("ex3.cmd", it.second, Command.Call("mom")) }
    pipeline("Jarvis my passcode is double four two one call dad").let {
        check("ex4.pc", it.first, "4421"); check("ex4.cmd", it.second, Command.Call("dad")) }
    pipeline("Jarvis call mom password is 124421 and then open youtube").let {
        check("ex5.pc", it.first, "124421") }
    pipeline("password is one two four for two one call mom").let {
        check("ex6.pc", it.first, "124421"); check("ex6.cmd", it.second, Command.Call("mom")) }
    check("bare1", CommandParser.extractPasscode("one two four four two one").passcode, "124421")
    check("bare2", CommandParser.extractPasscode("124421").passcode, "124421")
    check("bare3", CommandParser.extractPasscode("it's 124421").passcode, "124421")
    check("nopass", CommandParser.extractPasscode("call mom").passcode, null)
    check("pin-word", CommandParser.extractPasscode("open pinterest").passcode, null)
    check("redact", CommandParser.redact("call mom password 124421").contains("124421"), false)

    // --- calls
    check("call num", pipeline("call 98765 43210").second, Command.Call("98765 43210"))
    check("call polite", pipeline("can you please call mummy").second, Command.Call("mummy"))
    check("call make", pipeline("make a call to rahul").second, Command.Call("rahul"))
    check("call speaker", pipeline("call dad on speaker").second, Command.Call("dad"))

    // --- messages
    check("sms1", pipeline("send a message to mom saying I'll be late").second,
        Command.Message(Command.Channel.SMS, "mom", "I'll be late", "mom saying I'll be late"))
    check("sms2", pipeline("text rahul that the meeting is at five").second,
        Command.Message(Command.Channel.SMS, "rahul", "The meeting is at five", "rahul that the meeting is at five"))
    check("sms3", (pipeline("message mom I am reaching home").second as Command.Message).let { it.name to it.rest }, null to "mom I am reaching home")
    check("sms4", (pipeline("tell dad I'll call back").second as Command.Message).rest, "dad I'll call back")
    check("tell me", pipeline("tell me a joke").second is Command.Message, false)
    check("wa1", (pipeline("send a whatsapp message to mom saying hi").second as Command.Message).let { it.channel to it.name }, Command.Channel.WHATSAPP to "mom")
    check("wa2", (pipeline("message mom on whatsapp saying good night").second as Command.Message).let { Triple(it.channel, it.name, it.body) }, Triple(Command.Channel.WHATSAPP, "mom", "Good night"))
    check("wa3", (pipeline("whatsapp rahul hello there").second as Command.Message).channel, Command.Channel.WHATSAPP)
    check("mail1", (pipeline("send an email to john saying see you tomorrow").second as Command.Message).let { Triple(it.channel, it.name, it.body) }, Triple(Command.Channel.EMAIL, "john", "See you tomorrow"))
    check("comma", (pipeline("message mom, I'm home").second as Command.Message).let { it.name to it.body }, "mom" to "I'm home")
    check("send btn", pipeline("send").second, Command.ClickText("Send"))

    // --- emergency
    check("sos1", pipeline("Jarvis emergency").second, Command.Emergency)
    check("sos2", pipeline("I am being kidnapped").second, Command.Emergency)
    check("sos3", pipeline("sos").second, Command.Emergency)
    check("sos4", pipeline("I'm in danger").second, Command.Emergency)
    check("clear1", pipeline("I'm safe").second, Command.AllClear)
    check("clear2", pipeline("cancel emergency").second, Command.AllClear)
    check("clear3", pipeline("false alarm").second, Command.AllClear)
    check("not sos", pipeline("open emergency contacts").second, Command.OpenApp("emergency contacts"))

    // --- time things
    check("alarm1", pipeline("set an alarm for 6:30 a.m.").second, Command.Alarm(6, 30))
    check("alarm2", pipeline("set alarm for 7 pm").second, Command.Alarm(19, 0))
    check("alarm3", pipeline("wake me up at 7").second, Command.Alarm(7, 0))
    check("alarm4", pipeline("set an alarm for 12 am").second, Command.Alarm(0, 0))
    check("alarm5", pipeline("set alarm for 630 am").second, Command.Alarm(6, 30))
    check("timer1", pipeline("set a timer for 10 minutes").second, Command.Timer(600))
    check("timer2", pipeline("timer for 1 hour 30 minutes").second, Command.Timer(5400))
    check("timer3", pipeline("start a 5 minute timer").second, Command.Timer(300))
    check("timer4", pipeline("set a timer for half an hour").second, Command.Timer(1800))

    // --- hardware
    check("torch on", pipeline("turn on the flashlight").second, Command.Flashlight(true))
    check("torch off", pipeline("turn off torch").second, Command.Flashlight(false))
    check("vol up", pipeline("volume up").second, Command.Volume(Command.VolumeAction.UP))
    check("vol down", pipeline("make it quieter").second, Command.Volume(Command.VolumeAction.DOWN))
    check("cancel", pipeline("cancel that").second, Command.Cancel)
    check("never mind", pipeline("never mind").second, Command.Cancel)
    check("cancel alarm is not cancel", pipeline("cancel the alarm").second is Command.Cancel, false)
    check("vol set", pipeline("set volume to 40 percent").second, Command.Volume(Command.VolumeAction.SET, 40))
    check("vol max", pipeline("volume maximum").second, Command.Volume(Command.VolumeAction.MAX))
    check("mute", pipeline("mute").second, Command.Volume(Command.VolumeAction.MUTE))
    check("silent", pipeline("put the phone on silent").second, Command.Ringer(Command.RingerMode.SILENT))
    check("bright", pipeline("set brightness to 60 percent").second, Command.Brightness(Command.BrightnessAction.SET, 60))

    // --- media / nav / info
    check("pause", pipeline("pause").second, Command.Media(Command.MediaKey.PAUSE))
    check("next", pipeline("next song").second, Command.Media(Command.MediaKey.NEXT))
    check("play q", pipeline("play despacito on youtube").second, Command.PlayQuery("despacito", "youtube"))
    check("play q2", pipeline("play arijit singh songs").second, Command.PlayQuery("arijit singh songs", null))
    check("nav", pipeline("navigate to connaught place").second, Command.Navigate("connaught place"))
    check("time", pipeline("what's the time").second, Command.Tell(Command.Info.TIME))
    check("battery", pipeline("what is my battery level").second, Command.Tell(Command.Info.BATTERY))
    check("readnotif", pipeline("read my notifications").second, Command.ReadNotifications)

    // --- screen control
    check("back", pipeline("go back").second, Command.GlobalAction(Command.Global.BACK))
    check("home", pipeline("go home").second, Command.GlobalAction(Command.Global.HOME))
    check("lock", pipeline("lock the phone").second, Command.GlobalAction(Command.Global.LOCK))
    check("shot", pipeline("take a screenshot").second, Command.GlobalAction(Command.Global.SCREENSHOT))
    check("opennotif", pipeline("open notifications").second, Command.GlobalAction(Command.Global.NOTIFICATIONS))
    check("click", pipeline("tap the subscribe button").second, Command.ClickText("subscribe"))
    check("type", pipeline("type hello world").second, Command.TypeText("hello world"))

    // --- apps/web/misc
    check("open yt", pipeline("open youtube").second, Command.OpenApp("youtube"))
    check("open app suffix", pipeline("launch the camera app").second, Command.OpenApp("camera"))
    check("wifi", pipeline("turn on wifi").second, Command.SettingsPanel(Command.Panel.WIFI))
    check("bt", pipeline("turn off bluetooth").second, Command.SettingsPanel(Command.Panel.BLUETOOTH))
    check("search", pipeline("search for best pizza near me").second, Command.WebSearch("best pizza near me"))
    check("question", pipeline("who is the prime minister of india").second is Command.Question, true)
    check("answer", pipeline("answer the call").second, Command.AnswerCall)
    check("hangup", pipeline("hang up").second, Command.EndCall)
    check("shutdown", pipeline("shut down").second, Command.Shutdown)
    check("thanks", pipeline("thank you").second, Command.Thanks)
    check("hello", pipeline("hello").second, Command.Greeting)
    check("empty", CommandParser.parse("   "), Command.Empty)
    check("unknown", pipeline("blorp zang").second, Command.Unknown("blorp zang"))

    // --- risk
    check("risk call", Command.Call("x").risk(), Command.Risk.HIGH)
    check("risk sos", Command.Emergency.risk(), Command.Risk.NONE)
    check("risk torch", Command.Flashlight(true).risk(), Command.Risk.NORMAL)

    // --- fuzzy
    check("fz exact", Fuzzy.score("mom", "Mom"), 100)
    check("fz alias", Fuzzy.score("mummy", "Mom") >= 90, true)
    check("fz alias2", Fuzzy.score("mom", "Mother") >= 90, true)
    check("fz typo", Fuzzy.score("rahool", "Rahul") >= 60, true)
    check("fz token", Fuzzy.score("john", "John Smith") >= 80, true)
    check("fz none", Fuzzy.score("zebra", "Rahul") < 50, true)
    check("fz app", Fuzzy.score("youtube", "YouTube") , 100)
    check("fz app2", Fuzzy.score("you tube", "YouTube") >= 50, true)

    // --- other devices
    check("rem1", CommandParser.parse("tell my laptop to lock the screen"), Command.Remote("laptop", "lock the screen"))
    check("rem2", CommandParser.parse("on my laptop open chrome"), Command.Remote("laptop", "open chrome"))
    check("rem3", CommandParser.parse("on my laptop, volume up"), Command.Remote("laptop", "volume up"))
    check("rem4", CommandParser.parse("ask the computer to take a screenshot"), Command.Remote("computer", "take a screenshot"))
    check("rem5", CommandParser.parse("tell mom to call me"), CommandParser.parse("tell mom to call me").let { if (it is Command.Remote) Command.Unknown("BAD") else it })
    check("rem6", CommandParser.parse("tell mom to call me") is Command.Remote, false)
    check("sf1", CommandParser.parse("send my latest photo to my laptop"), Command.SendFile("latest photo", "laptop"))
    check("sf2", CommandParser.parse("send the resume to the laptop"), Command.SendFile("resume", "laptop"))
    check("sf3", CommandParser.parse("send hello to mom") is Command.SendFile, false)
    check("ff1", CommandParser.parse("get my resume from my laptop"), Command.FetchFile("resume", "laptop"))
    check("ff2", CommandParser.parse("send the report from my laptop to my phone"), Command.FetchFile("report", "laptop"))
    check("ld1", CommandParser.parse("which devices are online"), Command.ListDevices)
    check("ld2", CommandParser.parse("devices"), Command.ListDevices)
    check("risk remote", Command.Remote("laptop", "x").risk(), Command.Risk.HIGH)
    CommandParser.deviceNames = setOf("work laptop", "office")
    check("dyn1", CommandParser.parse("tell office to shut down"), Command.Remote("office", "shut down"))
    check("dyn2", CommandParser.parse("send the file to office"), Command.SendFile("file", "office"))
    CommandParser.deviceNames = emptySet()
    check("regress call", CommandParser.parse("call mom"), Command.Call("mom"))
    check("regress msg", CommandParser.parse("send message to mom saying hello") is Command.Message, true)

    println("\n$total checks, $failures failed")
    if (failures > 0) System.exit(1)
}
