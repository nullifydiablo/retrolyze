cmake_minimum_required(VERSION 3.20)
# cmake -S . -B build -G Ninja -DCMAKE_CXX_COMPILER=clang-cl -DCMAKE_BUILD_TYPE=Release
project(retrolyze LANGUAGES CXX)

if(NOT WIN32 OR NOT CMAKE_SIZEOF_VOID_P EQUAL 8
   OR NOT CMAKE_CXX_COMPILER_ARCHITECTURE_ID STREQUAL "x64"
   OR NOT CMAKE_CXX_COMPILER_ID STREQUAL "Clang"
   OR NOT CMAKE_CXX_COMPILER_FRONTEND_VARIANT STREQUAL "MSVC"
   OR NOT CMAKE_CXX_COMPILER_VERSION MATCHES "^20\\."
   OR NOT CMAKE_LINKER MATCHES "lld-link(\\.exe)?$")
    message(FATAL_ERROR "Use Windows x64 with clang-cl 20 and lld-link.")
endif()

set(JSON_INCLUDE_DIR "C:/Libraries" CACHE PATH "Directory containing nlohmann/json.hpp")
if(NOT EXISTS "${JSON_INCLUDE_DIR}/nlohmann/json.hpp")
    message(FATAL_ERROR "Set JSON_INCLUDE_DIR to the parent directory of nlohmann/json.hpp.")
endif()

function(configure_native target)
    set_target_properties(${target} PROPERTIES
        CXX_STANDARD 17 CXX_STANDARD_REQUIRED YES CXX_EXTENSIONS NO
        MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")
    target_compile_options(${target} PRIVATE /W4 /EHsc /utf-8)
    target_compile_definitions(${target} PRIVATE UNICODE _UNICODE WIN32_LEAN_AND_MEAN NOMINMAX)
    target_include_directories(${target} SYSTEM PRIVATE "${JSON_INCLUDE_DIR}")
endfunction()

add_executable(retrolyze WIN32
    src/decoder.cpp src/mesh.cpp src/pixels.cpp src/plan.cpp src/platform.cpp
    src/record.cpp src/png.cpp src/export.cpp src/main.cpp src/gui.cpp)
configure_native(retrolyze)
target_link_libraries(retrolyze PRIVATE kernel32 user32 gdi32 ws2_32 bcrypt crypt32
    ole32 shell32 comdlg32 comctl32 uuid windowscodecs advapi32)

include(CTest)
if(BUILD_TESTING)
    add_executable(takes_test tests/takes_test.cpp)
    configure_native(takes_test)
    add_test(NAME takes COMMAND takes_test)

    add_executable(pixels_test tests/pixels_test.cpp src/pixels.cpp)
    configure_native(pixels_test)
    add_test(NAME pixels COMMAND pixels_test)

    add_executable(mesh_test tests/mesh_test.cpp src/mesh.cpp)
    configure_native(mesh_test)
    set(TEST_MESH "" CACHE FILEPATH "Local AWMH v1 map")
    set(TEST_ANNOTATIONS "" CACHE FILEPATH "Reference annotations.jsonl containing rays")
    if(TEST_MESH AND TEST_ANNOTATIONS)
        add_test(NAME mesh COMMAND mesh_test "${TEST_MESH}" "${TEST_ANNOTATIONS}")
    endif()
endif()
