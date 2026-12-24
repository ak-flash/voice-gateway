cmake_minimum_required(VERSION 3.16)
project(giga_edge_host LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

option(GIGAEDGE_USE_SDK "Link with GigaEdge SDK graphs (requires SDK build, see README)" OFF)
set(GIGAEDGE_SDK_DIR "" CACHE PATH "Path to giga-edge-sdk checkout")
set(GIGAEDGE_DEPS_BUILD "" CACHE PATH "Path to built GigaEdge dependencies")

add_executable(giga-edge-host src/main.cpp)
target_compile_options(giga-edge-host PRIVATE -Wall -Wextra -Wpedantic)
target_compile_definitions(giga-edge-host PRIVATE GIGAEDGE_HOST_VERSION="0.1.0")

if(GIGAEDGE_USE_SDK)
  message(STATUS "GIGAEDGE_USE_SDK=ON: SDK integration target is not wired yet (see README); building stand-in IPC host")
endif()

install(TARGETS giga-edge-host RUNTIME DESTINATION bin)
