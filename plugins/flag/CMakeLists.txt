# FLAG v1: pitch/timing diagnostic VST3 (flags only, never processes audio) + offline CLI on the same core.

add_library(tk_flag_core STATIC FlagCore.cpp FlagMidi.cpp)
target_include_directories(tk_flag_core PUBLIC ${CMAKE_CURRENT_SOURCE_DIR})
target_compile_options(tk_flag_core PRIVATE $<$<CXX_COMPILER_ID:MSVC>:/W4 /fp:precise>)

add_executable(tk_flag_cli tk_flag_cli.cpp)
target_link_libraries(tk_flag_cli PRIVATE tk_flag_core)

juce_add_plugin(TkFlag
  COMPANY_NAME "ReaperToolkit"
  PLUGIN_MANUFACTURER_CODE Rtkt
  PLUGIN_CODE TkFg
  PRODUCT_NAME "TK Flag"
  FORMATS VST3
  IS_SYNTH FALSE
  NEEDS_MIDI_INPUT TRUE
  NEEDS_MIDI_OUTPUT TRUE
  VST3_CATEGORIES Fx Analyzer
  COPY_PLUGIN_AFTER_BUILD FALSE)
target_sources(TkFlag PRIVATE FlagProcessor.cpp FlagEditor.cpp FlagNudge.cpp)
target_compile_definitions(TkFlag PUBLIC
  JUCE_WEB_BROWSER=0 JUCE_USE_CURL=0 JUCE_VST3_CAN_REPLACE_VST2=0 JUCE_DISPLAY_SPLASH_SCREEN=0)
target_link_libraries(TkFlag PRIVATE
  tk_flag_core tk_common juce::juce_audio_utils
  juce::juce_recommended_config_flags juce::juce_recommended_warning_flags)
tk_install_vst3(TkFlag)
