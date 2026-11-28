var __create = Object.create;
var __defProp = Object.defineProperty;
var __getOwnPropDesc = Object.getOwnPropertyDescriptor;
var __getOwnPropNames = Object.getOwnPropertyNames;
var __getProtoOf = Object.getPrototypeOf;
var __hasOwnProp = Object.prototype.hasOwnProperty;
var __export = (target, all) => {
  for (var name in all)
    __defProp(target, name, { get: all[name], enumerable: true });
};
var __copyProps = (to, from, except, desc) => {
  if (from && typeof from === "object" || typeof from === "function") {
    for (let key of __getOwnPropNames(from))
      if (!__hasOwnProp.call(to, key) && key !== except)
        __defProp(to, key, { get: () => from[key], enumerable: !(desc = __getOwnPropDesc(from, key)) || desc.enumerable });
  }
  return to;
};
var __toESM = (mod, isNodeMode, target) => (target = mod != null ? __create(__getProtoOf(mod)) : {}, __copyProps(
  // If the importer is in node compatibility mode or this is not an ESM
  // file that has been converted to a CommonJS file using a Babel-
  // compatible transform (i.e. "__esModule" has not been set), then set
  // "default" to the CommonJS "module.exports" for node compatibility.
  isNodeMode || !mod || !mod.__esModule ? __defProp(target, "default", { value: mod, enumerable: true }) : target,
  mod
));
var __toCommonJS = (mod) => __copyProps(__defProp({}, "__esModule", { value: true }), mod);
var __decorateClass = (decorators, target, key, kind) => {
  var result = kind > 1 ? void 0 : kind ? __getOwnPropDesc(target, key) : target;
  for (var i = decorators.length - 1, decorator; i >= 0; i--)
    if (decorator = decorators[i])
      result = (kind ? decorator(target, key, result) : decorator(result)) || result;
  if (kind && result) __defProp(target, key, result);
  return result;
};

// <stdin>
var stdin_exports = {};
__export(stdin_exports, {
  EventBus: () => EventBus,
  Mqtt: () => Mqtt,
  errors: () => errors,
  setConfig: () => setConfig
});
module.exports = __toCommonJS(stdin_exports);

// fixture:mqtt.ts
var import_node_fs = __toESM(require("node:fs"));

// fixture:bind-decorator
function bind(target, key, descriptor) {
  return descriptor;
}

// fixture:mqtt
var connectAsync = () => {
  throw Error("Network disabled in verification fixture");
};

// fixture:./util/logger
var errors = [];
var logger_default = { info() {
}, debug() {
}, warning() {
}, error(...args) {
  errors.push(args);
} };

// fixture:./util/settings
var value = { mqtt: { base_topic: "fmai-verification", force_disable_retain: false } };
var get = () => value;
var setConfig = (v) => {
  value = v;
};

// fixture:./util/utils
var utils_default = {};

// fixture:mqtt.ts
var NS = "z2m:mqtt";
var Mqtt = class {
  fmaiBeforePublish;
  publishedTopics = /* @__PURE__ */ new Set();
  connectionTimer;
  client;
  eventBus;
  republishRetainedTimer;
  defaultPublishOptions;
  retainedMessages = {};
  get info() {
    return {
      version: this.client.options.protocolVersion,
      server: `${this.client.options.protocol}://${this.client.options.host}:${this.client.options.port}`
    };
  }
  get stats() {
    return {
      connected: this.isConnected(),
      queued: this.client.queue.length
    };
  }
  constructor(eventBus) {
    this.eventBus = eventBus;
    this.defaultPublishOptions = {
      clientOptions: {},
      baseTopic: get().mqtt.base_topic,
      skipLog: false,
      skipReceive: true,
      meta: {}
    };
  }
  async connect() {
    const mqttSettings = get().mqtt;
    logger_default.info(`Connecting to MQTT server at ${mqttSettings.server}`);
    const options = {
      will: {
        topic: `${get().mqtt.base_topic}/bridge/state`,
        payload: Buffer.from(JSON.stringify({ state: "offline" })),
        retain: !get().mqtt.force_disable_retain,
        qos: 1
      },
      properties: { maximumPacketSize: mqttSettings.maximum_packet_size }
    };
    if (mqttSettings.version) {
      options.protocolVersion = mqttSettings.version;
    }
    if (mqttSettings.keepalive) {
      logger_default.debug(`Using MQTT keepalive: ${mqttSettings.keepalive}`);
      options.keepalive = mqttSettings.keepalive;
    }
    if (mqttSettings.ca) {
      logger_default.debug(`MQTT SSL/TLS: Path to CA certificate = ${mqttSettings.ca}`);
      options.ca = import_node_fs.default.readFileSync(mqttSettings.ca);
    }
    if (mqttSettings.key && mqttSettings.cert) {
      logger_default.debug(`MQTT SSL/TLS: Path to client key = ${mqttSettings.key}`);
      logger_default.debug(`MQTT SSL/TLS: Path to client certificate = ${mqttSettings.cert}`);
      options.key = import_node_fs.default.readFileSync(mqttSettings.key);
      options.cert = import_node_fs.default.readFileSync(mqttSettings.cert);
    }
    if (mqttSettings.user && mqttSettings.password) {
      logger_default.debug(`Using MQTT login with username: ${mqttSettings.user}`);
      options.username = mqttSettings.user;
      options.password = mqttSettings.password;
    } else if (mqttSettings.user) {
      logger_default.debug(`Using MQTT login with username only: ${mqttSettings.user}`);
      options.username = mqttSettings.user;
    } else {
      logger_default.debug("Using MQTT anonymous login");
    }
    if (mqttSettings.client_id) {
      logger_default.debug(`Using MQTT client ID: '${mqttSettings.client_id}'`);
      options.clientId = mqttSettings.client_id;
    }
    if (mqttSettings.reject_unauthorized !== void 0 && !mqttSettings.reject_unauthorized) {
      logger_default.debug("MQTT reject_unauthorized set false, ignoring certificate warnings.");
      options.rejectUnauthorized = false;
    }
    if (mqttSettings.server_name) {
      logger_default.debug(`MQTT SSL/TLS: SNI server name = ${mqttSettings.server_name}`);
      options.servername = mqttSettings.server_name;
    }
    this.client = await connectAsync(mqttSettings.server, options);
    this.client.stream.setMaxListeners(0);
    this.client.on("error", (err) => {
      logger_default.error(`MQTT error: ${err.message}`);
    });
    if (mqttSettings.version != null && mqttSettings.version >= 5) {
      this.client.on("disconnect", (packet) => {
        logger_default.error(`MQTT disconnect: reason ${packet.reasonCode} (${packet.properties?.reasonString})`);
      });
    }
    this.client.on("message", this.onMessage);
    await this.onConnect();
    this.client.on("connect", this.onConnect);
    this.connectionTimer = setInterval(() => {
      if (!this.isConnected()) {
        logger_default.error("Not connected to MQTT server!");
      }
    }, utils_default.seconds(10));
  }
  async disconnect() {
    clearTimeout(this.connectionTimer);
    clearTimeout(this.republishRetainedTimer);
    const stateData = { state: "offline" };
    if (this.client) {
      await this.publish("bridge/state", JSON.stringify(stateData), { clientOptions: { retain: true } });
    }
    this.eventBus.removeListeners(this);
    logger_default.info("Disconnecting from MQTT server");
    await this.client?.endAsync();
  }
  async subscribe(topic) {
    await this.client.subscribeAsync(topic);
  }
  async unsubscribe(topic) {
    await this.client.unsubscribeAsync(topic);
  }
  async onConnect() {
    logger_default.info("Connected to MQTT server");
    clearTimeout(this.republishRetainedTimer);
    this.republishRetainedTimer = setTimeout(async () => {
      for (const msg of Object.values(this.retainedMessages)) {
        await this.publish(msg.topic, msg.payload, msg.options);
      }
    }, 2e3);
    const stateData = { state: "online" };
    await this.publish("bridge/state", JSON.stringify(stateData), { clientOptions: { retain: true, qos: 1 } });
    await this.subscribe(`${get().mqtt.base_topic}/#`);
  }
  onMessage(topic, message) {
    if (!this.publishedTopics.has(topic)) {
      logger_default.debug(() => `Received MQTT message on '${topic}' with data '${message.toString()}'`, NS);
      this.eventBus.emitMQTTMessage({ topic, message: message.toString() });
    }
    if (this.republishRetainedTimer && topic === `${get().mqtt.base_topic}/bridge/info`) {
      clearTimeout(this.republishRetainedTimer);
      this.republishRetainedTimer = void 0;
    }
  }
  isConnected() {
    return this.client && !this.client.reconnecting && !this.client.disconnecting && !this.client.disconnected;
  }
  async publish(topic, payload, options = {}) {
    if (topic.includes("+") || topic.includes("#")) {
      logger_default.error(`Topic '${topic}' includes wildcard characters, skipping publish.`);
      return;
    }
    const finalOptions = { ...this.defaultPublishOptions, ...options };
    topic = `${finalOptions.baseTopic}/${topic}`;
    if (finalOptions.skipReceive) {
      this.publishedTopics.add(topic);
    }
    if (finalOptions.clientOptions.retain) {
      if (payload) {
        this.retainedMessages[topic] = { payload, options: finalOptions, topic: topic.substring(finalOptions.baseTopic.length + 1) };
      } else {
        delete this.retainedMessages[topic];
      }
    }
    let fmaiWireOptions;
    if (this.fmaiBeforePublish) {
      fmaiWireOptions = { ...finalOptions.clientOptions };
      if (get().mqtt.force_disable_retain) fmaiWireOptions.retain = false;
      const frame = { topic, payload: Buffer.from(payload, "utf8"), qos: fmaiWireOptions.qos ?? 0, retain: fmaiWireOptions.retain ?? false, receivedAt: (/* @__PURE__ */ new Date()).toISOString() };
      const receipt = this.fmaiBeforePublish(frame);
      if (receipt && typeof receipt.then === "function") {
        Promise.resolve(receipt).catch(() => {
        });
        throw new Error("FMAI_JOURNAL_ASYNC_GATE");
      }
      if (!receipt || !/^[a-f0-9]{64}$/.test(receipt.sha256) || !receipt.id || !Buffer.isBuffer(receipt.payload) || !receipt.payload.equals(frame.payload) || receipt.metadata.topic !== topic || receipt.metadata.qos !== frame.qos || receipt.metadata.retain !== frame.retain) throw new Error("FMAI_JOURNAL_RECEIPT_UNCONFIRMED");
    }
    this.eventBus.emitMQTTMessagePublished({ topic, payload, options: finalOptions });
    if (!this.isConnected()) {
      if (!finalOptions.skipLog) {
        logger_default.error("Not connected to MQTT server!");
        logger_default.error(`Cannot send message: topic: '${topic}', payload: '${payload}`);
      }
      return;
    }
    let clientOptions = fmaiWireOptions ?? finalOptions.clientOptions;
    if (!fmaiWireOptions && get().mqtt.force_disable_retain) {
      clientOptions = { ...finalOptions.clientOptions, retain: false };
    }
    if (!finalOptions.skipLog) {
      logger_default.info(() => `MQTT publish: topic '${topic}', payload '${payload}'`, NS);
    }
    try {
      await this.client.publishAsync(topic, payload, clientOptions);
    } catch (error) {
      if (!finalOptions.skipLog) {
        logger_default.error(`MQTT server error: ${error.message}`);
        logger_default.error(`Could not send message: topic: '${topic}', payload: '${payload}`);
      }
    }
  }
};
__decorateClass([
  bind
], Mqtt.prototype, "onConnect", 1);
__decorateClass([
  bind
], Mqtt.prototype, "onMessage", 1);

// fixture:eventBus.ts
var import_node_events = __toESM(require("node:events"));
var EventBus = class {
  callbacksByExtension = /* @__PURE__ */ new Map();
  emitter = new import_node_events.default.EventEmitter();
  stats = { devices: /* @__PURE__ */ new Map(), mqtt: { published: 0, received: 0 } };
  constructor() {
    this.emitter.setMaxListeners(100);
  }
  emitAdapterDisconnected() {
    this.emitter.emit("adapterDisconnected");
  }
  onAdapterDisconnected(key, callback) {
    this.on("adapterDisconnected", callback, key);
  }
  emitPermitJoinChanged(data) {
    this.emitter.emit("permitJoinChanged", data);
  }
  onPermitJoinChanged(key, callback) {
    this.on("permitJoinChanged", callback, key);
  }
  emitEntityRenamed(data) {
    this.emitter.emit("entityRenamed", data);
  }
  onEntityRenamed(key, callback) {
    this.on("entityRenamed", callback, key);
  }
  emitEntityRemoved(data) {
    this.emitter.emit("entityRemoved", data);
  }
  onEntityRemoved(key, callback) {
    this.on("entityRemoved", callback, key);
  }
  emitLastSeenChanged(data) {
    this.emitter.emit("lastSeenChanged", data);
    const device = this.stats.devices.get(data.device.ieeeAddr);
    if (device?.lastSeenChanges) {
      device.lastSeenChanges.messages += 1;
    } else {
      this.stats.devices.set(data.device.ieeeAddr, {
        lastSeenChanges: { messages: 1, first: Date.now() },
        leaveCounts: 0,
        networkAddressChanges: 0
      });
    }
  }
  onLastSeenChanged(key, callback) {
    this.on("lastSeenChanged", callback, key);
  }
  emitDeviceNetworkAddressChanged(data) {
    this.emitter.emit("deviceNetworkAddressChanged", data);
    const device = this.stats.devices.get(data.device.ieeeAddr);
    if (device) {
      device.networkAddressChanges += 1;
    } else {
      this.stats.devices.set(data.device.ieeeAddr, { leaveCounts: 0, networkAddressChanges: 1 });
    }
  }
  onDeviceNetworkAddressChanged(key, callback) {
    this.on("deviceNetworkAddressChanged", callback, key);
  }
  emitDeviceAnnounce(data) {
    this.emitter.emit("deviceAnnounce", data);
  }
  onDeviceAnnounce(key, callback) {
    this.on("deviceAnnounce", callback, key);
  }
  emitDeviceInterview(data) {
    this.emitter.emit("deviceInterview", data);
  }
  onDeviceInterview(key, callback) {
    this.on("deviceInterview", callback, key);
  }
  emitDeviceJoined(data) {
    this.emitter.emit("deviceJoined", data);
  }
  onDeviceJoined(key, callback) {
    this.on("deviceJoined", callback, key);
  }
  emitEntityOptionsChanged(data) {
    this.emitter.emit("entityOptionsChanged", data);
  }
  onEntityOptionsChanged(key, callback) {
    this.on("entityOptionsChanged", callback, key);
  }
  emitExposesChanged(data) {
    this.emitter.emit("exposesChanged", data);
  }
  onExposesChanged(key, callback) {
    this.on("exposesChanged", callback, key);
  }
  emitDeviceLeave(data) {
    this.emitter.emit("deviceLeave", data);
    const device = this.stats.devices.get(data.ieeeAddr);
    if (device) {
      device.leaveCounts += 1;
    } else {
      this.stats.devices.set(data.ieeeAddr, { leaveCounts: 1, networkAddressChanges: 0 });
    }
  }
  onDeviceLeave(key, callback) {
    this.on("deviceLeave", callback, key);
  }
  emitDeviceMessage(data) {
    this.emitter.emit("deviceMessage", data);
  }
  onDeviceMessage(key, callback) {
    this.on("deviceMessage", callback, key);
  }
  emitMQTTMessage(data) {
    this.emitter.emit("mqttMessage", data);
    this.stats.mqtt.received += 1;
  }
  onMQTTMessage(key, callback) {
    this.on("mqttMessage", callback, key);
  }
  emitMQTTMessagePublished(data) {
    this.emitter.emit("mqttMessagePublished", data);
    this.stats.mqtt.published += 1;
  }
  onMQTTMessagePublished(key, callback) {
    this.on("mqttMessagePublished", callback, key);
  }
  emitPublishEntityState(data) {
    this.emitter.emit("publishEntityState", data);
  }
  onPublishEntityState(key, callback) {
    this.on("publishEntityState", callback, key);
  }
  emitGroupMembersChanged(data) {
    this.emitter.emit("groupMembersChanged", data);
  }
  onGroupMembersChanged(key, callback) {
    this.on("groupMembersChanged", callback, key);
  }
  emitDevicesChanged() {
    this.emitter.emit("devicesChanged");
  }
  onDevicesChanged(key, callback) {
    this.on("devicesChanged", callback, key);
  }
  emitScenesChanged(data) {
    this.emitter.emit("scenesChanged", data);
  }
  onScenesChanged(key, callback) {
    this.on("scenesChanged", callback, key);
  }
  emitReconfigure(data) {
    this.emitter.emit("reconfigure", data);
  }
  onReconfigure(key, callback) {
    this.on("reconfigure", callback, key);
  }
  emitStateChange(data) {
    this.emitter.emit("stateChange", data);
  }
  onStateChange(key, callback) {
    this.on("stateChange", callback, key);
  }
  emitExposesAndDevicesChanged(device) {
    this.emitDevicesChanged();
    this.emitExposesChanged({ device });
  }
  on(event, callback, key) {
    if (!this.callbacksByExtension.has(key.constructor.name)) {
      this.callbacksByExtension.set(key.constructor.name, []);
    }
    const typedCallback = callback;
    const wrappedCallback = (async (...args) => {
      try {
        await typedCallback(...args);
      } catch (error) {
        logger_default.error(`EventBus error '${key.constructor.name}/${event}': ${error.message}`);
        logger_default.debug(error.stack);
      }
    });
    this.callbacksByExtension.get(key.constructor.name).push({ event, callback: wrappedCallback });
    this.emitter.on(event, wrappedCallback);
  }
  removeListeners(key) {
    const callbacks = this.callbacksByExtension.get(key.constructor.name);
    if (callbacks) {
      for (const cb of callbacks) {
        this.emitter.removeListener(cb.event, cb.callback);
      }
    }
  }
};
// Annotate the CommonJS export names for ESM import in node:
0 && (module.exports = {
  EventBus,
  Mqtt,
  errors,
  setConfig
});
