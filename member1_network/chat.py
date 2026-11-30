DIRECT_MESSAGE = 0x18
GROUP_MESSAGE = 0x19
MAX_TEXT_BYTES = 1000

class Chat:
    def __init__(self, layer):
        self.layer = layer
        layer.register(DIRECT_MESSAGE, self.on_dm)
        layer.register(GROUP_MESSAGE, self.on_gm)

    def send_dm(self, peer_id, text):
        if len(text.encode("utf-8")) > MAX_TEXT_BYTES:                 
            return False
        self.layer.send_reliable(peer_id, DIRECT_MESSAGE, {"text": text})                      
        return True
    def send_gm(self, text):
        if len(text.encode("utf-8")) > MAX_TEXT_BYTES:                   
            return False
        self.layer.broadcast_reliable(GROUP_MESSAGE, {"text": text})     
        return True

    def on_dm(self, pkt, addr):
        print(f"[DM from {pkt['sender_id']}] {pkt['payload']['text']}")

    def on_gm(self, pkt, addr):
        print(f"[ALL from {pkt['sender_id']}] {pkt['payload']['text']}")