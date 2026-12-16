// Compare the bounded codec formatter with its original formatting contract.
// Including this implementation exposes only the private Writer to this test.
#include "compact.cpp"
#include <algorithm>
#include <cassert>
#include <cstdio>
#include <limits>

static void check(std::uint32_t value, bool hex, unsigned width) {
    char expected[16];
    int count=std::snprintf(expected,sizeof(expected),hex ? "%0*x" : "%0*u",
                            static_cast<int>(width),static_cast<unsigned>(value));
    scout_v2::Writer writer;
    writer.num(value,hex,width);
    assert(count>=0);
    if(static_cast<unsigned>(count)>=sizeof(expected)) {
        assert(!writer.good && writer.n==0);
        return;
    }
    assert(writer.good && writer.n==static_cast<unsigned>(count));
    assert(!std::memcmp(writer.b.data(),expected,writer.n));
    // Every output boundary retains the prefix and refuses overflow. The
    // sanitizer also checks that the ten-digit scratch never writes past it.
    for(unsigned room=0;room<=static_cast<unsigned>(count)+1;++room) {
        scout_v2::Writer bounded;
        bounded.b.fill(0xa5);
        const auto start=bounded.b.size()-room;
        bounded.n=start;
        bounded.num(value,hex,width);
        auto copied=std::min<std::size_t>(room,static_cast<unsigned>(count));
        assert(bounded.good==(room>=static_cast<unsigned>(count)));
        assert(bounded.n==start+copied);
        assert(!std::memcmp(bounded.b.data()+start,expected,copied));
        for(std::size_t i=0;i<start;++i) assert(bounded.b[i]==0xa5);
    }
}

int main() {
    const std::uint32_t edges[]={0,1,9,10,15,16,99,100,127,128,255,256,999,1000,
        65535,65536,999999999,1000000000,0x7fffffff,0x80000000,0xfffffffe,0xffffffff};
    for(auto value:edges) for(bool hex:{false,true}) for(unsigned width:{0u,1u,4u,8u,10u,15u,16u})
        check(value,hex,width);
    std::uint32_t random=0x65023200;
    for(unsigned i=0;i<20000;++i) {
        random^=random<<13;random^=random>>17;random^=random<<5;
        check(random,i%2,i%17);
    }
    scout_v2::Writer invalid;
    invalid.num(0,false,std::numeric_limits<unsigned>::max());
    assert(!invalid.good && !invalid.n);
    std::puts("Bounded decimal/hex formatter matches libc and output boundaries.");
}
