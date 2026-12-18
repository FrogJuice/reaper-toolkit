cmake_minimum_required(VERSION 3.25)
project(ReaperToolkitPlugins VERSION 0.1.0 LANGUAGES C CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")

set(TK_ROOT ${CMAKE_CURRENT_SOURCE_DIR}/..)
add_subdirectory(${TK_ROOT}/third_party/JUCE ${CMAKE_BINARY_DIR}/JUCE)

# Per-user VST3 folder (no admin needed, already on REAPER's scan path).
set(TK_VST3_INSTALL_DIR "$ENV{LOCALAPPDATA}/Programs/Common/VST3" CACHE PATH "Where built VST3s are copied")
option(TK_INSTALL_AFTER_BUILD "Copy VST3 bundles to TK_VST3_INSTALL_DIR after build" ON)

# Shared helpers: REAPER host API access (GUI thread only).
add_library(tk_common STATIC common/tk_reaper_host.cpp)
target_include_directories(tk_common PUBLIC common ${TK_ROOT}/third_party/reaper-sdk/sdk)
target_link_libraries(tk_common PUBLIC juce::juce_core juce::juce_events juce_vst3_headers)
target_compile_definitions(tk_common PUBLIC JUCE_STANDALONE_APPLICATION=0)

# Streaming analysis core v1 (no JUCE). Shared by MASTER/FLAG and the tk_analyze test CLI.
add_library(tk_analysis STATIC common/analysis/tk_analysis.cpp)
target_include_directories(tk_analysis PUBLIC common/analysis)
target_compile_options(tk_analysis PRIVATE $<$<CXX_COMPILER_ID:MSVC>:/W4 /fp:precise>)
add_executable(tk_analyze common/analysis/tk_analyze_cli.cpp)
target_link_libraries(tk_analyze PRIVATE tk_analysis)

function(tk_install_vst3 target)
  if(TK_INSTALL_AFTER_BUILD)
    get_target_property(_name ${target} JUCE_PRODUCT_NAME)
    add_custom_command(TARGET ${target}_VST3 POST_BUILD
      COMMAND ${CMAKE_COMMAND} -E make_directory "${TK_VST3_INSTALL_DIR}"
      COMMAND ${CMAKE_COMMAND} -E copy_directory
              "$<GENEX_EVAL:$<TARGET_PROPERTY:${target}_VST3,JUCE_PLUGIN_ARTEFACT_FILE>>"
              "${TK_VST3_INSTALL_DIR}/${_name}.vst3"
      COMMENT "Installing ${_name}.vst3 to ${TK_VST3_INSTALL_DIR}")
  endif()
endfunction()

add_subdirectory(hello)
add_subdirectory(master)
add_subdirectory(flag)
