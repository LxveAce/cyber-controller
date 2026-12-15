class Ch341Bridge:
    def __init__(self, dev, out_endpoint):
        self._dev = dev
        self._out_endpoint = out_endpoint

    def transfer(self, data):
        return self._dev.write(self._out_endpoint, data)
