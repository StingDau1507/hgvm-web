package stdnet

import (
	"net"

	"github.com/pion/transport/v3"
	"github.com/wlynxg/anet"
)

// HGVM: bỏ địa chỉ Tailscale (100.64.0.0/10, fd7a:115c:a1e0::/48). Máy đang bật Tailscale mà đưa địa chỉ này làm ứng viên
// ICE thì đường hầm sẽ chui vào Tailscale (vòng DERP nước ngoài) – 30/11/2026.
var skipNets = func() []*net.IPNet {
	var r []*net.IPNet
	for _, c := range []string{"100.64.0.0/10", "fd7a:115c:a1e0::/48"} {
		_, n, _ := net.ParseCIDR(c)
		r = append(r, n)
	}
	return r
}()

func skipAddr(a net.Addr) bool {
	var ip net.IP
	switch v := a.(type) {
	case *net.IPNet:
		ip = v.IP
	case *net.IPAddr:
		ip = v.IP
	default:
		return false
	}
	for _, n := range skipNets {
		if n.Contains(ip) {
			return true
		}
	}
	return false
}

// HGVM: dùng anet thay net.Interfaces – Android 11+ cấm app đọc netlink RTM_GETLINK.

type pionDiscover struct {
}

func (d pionDiscover) iFaces() ([]*transport.Interface, error) {
	ifs := []*transport.Interface{}

	oifs, err := anet.Interfaces()
	if err != nil {
		return nil, err
	}

	for _, oif := range oifs {
		ifc := transport.NewInterface(oif)

		addrs, err := anet.InterfaceAddrsByInterface(&oif)
		if err != nil {
			return nil, err
		}

		n := 0
		for _, addr := range addrs {
			if skipAddr(addr) {
				continue
			}
			ifc.AddAddress(addr)
			n++
		}

		if n > 0 || len(addrs) == 0 {
			ifs = append(ifs, ifc)
		}
	}

	return ifs, nil
}
