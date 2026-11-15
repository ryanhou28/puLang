cmake_minimum_required(VERSION 3.22)

# puLang Live: a MIDI effect that plays one part of a puLang song from the host's
# playhead, fetched from `pulang serve`. See README.md.
project(PulangLive VERSION 0.1.0 LANGUAGES C CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)
set(CMAKE_OSX_DEPLOYMENT_TARGET "11.0" CACHE STRING "")

# JUCE. To build from a JUCE already on disk, pass
#   -DFETCHCONTENT_SOURCE_DIR_JUCE=/path/to/JUCE
include(FetchContent)
FetchContent_Declare(
    JUCE
    GIT_REPOSITORY https://github.com/juce-framework/JUCE.git
    GIT_TAG 8.0.4
    GIT_SHALLOW TRUE
)
FetchContent_MakeAvailable(JUCE)

set(PULANG_COMMON_DEFINITIONS
    JUCE_WEB_BROWSER=0
    JUCE_USE_CURL=0
    JUCE_VST3_CAN_REPLACE_VST2=0
    JUCE_DISPLAY_SPLASH_SCREEN=0
    JUCE_REPORT_APP_USAGE=0
)

juce_add_plugin(PulangLive
    COMPANY_NAME "puLang"
    BUNDLE_ID "dev.pulang.live"
    PLUGIN_MANUFACTURER_CODE Pulg
    PLUGIN_CODE Plv1
    FORMATS AU
    PRODUCT_NAME "puLang Live"
    DESCRIPTION "Plays a part of a puLang song from the host's playhead"
    IS_SYNTH FALSE
    NEEDS_MIDI_INPUT TRUE
    NEEDS_MIDI_OUTPUT TRUE
    IS_MIDI_EFFECT TRUE
    AU_MAIN_TYPE kAudioUnitType_MIDIProcessor
    EDITOR_WANTS_KEYBOARD_FOCUS TRUE
    COPY_PLUGIN_AFTER_BUILD TRUE
)

target_sources(PulangLive PRIVATE
    Source/Http.cpp
    Source/Part.cpp
    Source/PartClient.cpp
    Source/Player.cpp
    Source/PluginEditor.cpp
    Source/PluginProcessor.cpp
    Source/PrintMidi.cpp
    Source/RegionReader.cpp
)
target_compile_definitions(PulangLive PUBLIC ${PULANG_COMMON_DEFINITIONS})
target_link_libraries(PulangLive
    PRIVATE
        juce::juce_audio_utils
    PUBLIC
        juce::juce_recommended_config_flags
        juce::juce_recommended_warning_flags
)

# The player against a simulated host, with no plugin or DAW involved
juce_add_console_app(PulangPlayerTests PRODUCT_NAME "pulang-player-tests")
target_sources(PulangPlayerTests PRIVATE tests/PlayerTests.cpp Source/Part.cpp Source/Player.cpp
    Source/PrintMidi.cpp Source/RegionReader.cpp)
target_compile_definitions(PulangPlayerTests PRIVATE ${PULANG_COMMON_DEFINITIONS})
target_link_libraries(PulangPlayerTests PRIVATE juce::juce_audio_basics juce::juce_core
    PUBLIC juce::juce_recommended_config_flags)

# The installed Audio Unit, loaded as a DAW loads it, against a running `pulang serve`
juce_add_console_app(PulangHostCheck PRODUCT_NAME "pulang-host-check" PLUGINHOST_AU TRUE)
target_sources(PulangHostCheck PRIVATE tools/HostCheck.cpp Source/Http.cpp Source/Part.cpp)
target_compile_definitions(PulangHostCheck PRIVATE ${PULANG_COMMON_DEFINITIONS})
target_link_libraries(PulangHostCheck PRIVATE juce::juce_audio_processors juce::juce_events
    PUBLIC juce::juce_recommended_config_flags)
