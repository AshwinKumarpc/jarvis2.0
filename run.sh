#!/bin/sh
# Compiles the pure-Kotlin parser + tests with the Kotlin compiler bundled in Gradle, then runs them.
set -e
cd "$(dirname "$0")"
GL=${GRADLE_LIB:-/opt/gradle-8.14.3/lib}
CP=$(ls $GL/kotlin-*.jar $GL/annotations*.jar $GL/trove4j*.jar $GL/kotlinx-coroutines-core-jvm*.jar | tr '\n' ':')
S=../../android/app/src/main/java/com/example/jarvis
rm -rf out; mkdir out
java -cp "$CP" org.jetbrains.kotlin.cli.jvm.K2JVMCompiler -no-stdlib -no-reflect -cp $GL/kotlin-stdlib-2.0.21.jar -d out $S/Command.kt $S/Fuzzy.kt $S/CommandParser.kt ParserTest.kt
java -cp out:$GL/kotlin-stdlib-2.0.21.jar ParserTestKt
