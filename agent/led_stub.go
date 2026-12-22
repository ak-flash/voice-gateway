//go:build !linux

package main

import "unsafe"

func aw20072Ioctl(_ uintptr, _ uintptr, _ unsafe.Pointer) error {
	return nil
}
